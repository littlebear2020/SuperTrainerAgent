"""「管理员加一条对话模型 → 实际 run」的共用步骤（批次 1b 行为级）。

两条用例共用：``test_model_config_run_e2e.py``（上游是进程内的假服务，默认跑）与
``test_model_config_live.py``（真实付费上游，opt-in）。这里只有与上游无关的部分——
起一个带真实 lifespan 的网关、经管理端 HTTP 写入口加一条对话模型、等名册时钟把它物化、
按 run 路径解析出模型并真跑一轮。
"""

from __future__ import annotations

import asyncio
import secrets as pysecrets
import time
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import MagicMock

import httpx
import yaml
from _router_auth_helpers import make_authed_test_app
from fastapi import FastAPI
from langchain_core.messages import HumanMessage

from app.gateway.auth.models import User
from app.gateway.csrf_middleware import CSRF_COOKIE_NAME, CSRF_HEADER_NAME, CSRFMiddleware
from app.gateway.routers import admin_model_config
from app.gateway.routers.models import router as models_router
from deerflow.config.app_config import AppConfig
from deerflow.persistence.engine import close_engine, init_engine

ADMIN_ID = "33333333-3333-3333-3333-333333333333"
CSRF = "model-config-run-csrf"
#: 与 1a 起的默认 provider 类一致：对话模型条目不写 use 时的落点
DEFAULT_USE = "deerflow.models.patched_openai:PatchedChatOpenAI"


def write_startup_config(tmp_path, monkeypatch, seed_model: dict[str, Any], *, seed_key_env: str) -> AppConfig:
    """写一份只有一个模型的 yaml 名册（首启 seed 的来源）并当成 ``DEER_FLOW_CONFIG_PATH``；返回照生产口径加载的配置。

    ``seed_model`` 里的 ``api_key`` 写成 ``$<seed_key_env>``：seed 只迁移 env 引用，不复制明文。"""
    monkeypatch.setenv(seed_key_env, "seed-" + pysecrets.token_hex(8))
    entry = {**seed_model, "api_key": f"${seed_key_env}"}
    config_file = tmp_path / "config.yaml"
    config_file.write_text(yaml.safe_dump({"sandbox": {"use": "local"}, "models": [entry]}), encoding="utf-8")
    monkeypatch.setenv("DEER_FLOW_CONFIG_PATH", str(config_file))
    return AppConfig.from_file(str(config_file))


async def _noop_warm(*_args, **_kwargs) -> None:
    return None


def patch_runtime(gateway_app, tmp_path, monkeypatch, startup_config: AppConfig) -> None:
    """与 lifespan 接线用例同一套打桩：运行时只起一个临时库，配置恒返回 ``startup_config``。
    ``POLL_SECONDS`` 不动——这两条用例要的就是真实的轮询周期。"""

    @asynccontextmanager
    async def runtime_with_db(_app, _startup_config):
        await init_engine("sqlite", url=f"sqlite+aiosqlite:///{tmp_path / 'model-config-run.db'}", sqlite_dir=str(tmp_path))
        try:
            yield
        finally:
            await close_engine()

    monkeypatch.setattr(gateway_app, "langgraph_runtime", runtime_with_db)
    monkeypatch.setattr(gateway_app, "get_app_config", lambda: startup_config)
    monkeypatch.setattr(gateway_app, "get_gateway_config", lambda: MagicMock(host="x", port=0))
    monkeypatch.setattr(gateway_app, "_warm_tiktoken_encoding_cache", _noop_warm)


def make_gateway_app() -> FastAPI:
    """挂了管理端路由与 ``/api/models`` 的管理员 app，带真实 CSRF 中间件。

    不覆盖 ``deps.get_config``：路由与 run 一样读 overlay 之后的 ``get_app_config()``，这正是要验的路径。
    """
    app = make_authed_test_app(user_factory=lambda: User(email=f"{ADMIN_ID}@example.com", password_hash="x", system_role="admin", id=ADMIN_ID))
    app.add_middleware(CSRFMiddleware)
    app.include_router(admin_model_config.router)
    app.include_router(models_router)
    return app


def admin_client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gateway.test", cookies={CSRF_COOKIE_NAME: CSRF}, headers={CSRF_HEADER_NAME: CSRF})


async def _post(client: httpx.AsyncClient, path: str, body: dict[str, Any]) -> dict[str, Any]:
    response = await client.post(path, json=body)
    assert response.status_code == 201, response.text
    return response.json()


async def add_llm_through_admin_api(
    client: httpx.AsyncClient,
    *,
    name: str,
    model: str,
    base_url: str,
    credential: dict[str, Any],
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """管理员在「模型渠道」里建渠道、加凭据，再在「能力配置」里挂一条对话模型。返回 {channel, binding}。"""
    channel = await _post(client, "/api/admin/model-channels", {"name": f"channel-{name}", "protocol_family": "openai_chat", "base_url": base_url, "auth_style": "bearer"})
    await _post(client, f"/api/admin/model-channels/{channel['id']}/credentials", {"label": "run 验收", **credential})
    body: dict[str, Any] = {"channel_id": channel["id"], "capability": "llm", "name": name, "upstream_model": model}
    if params:
        body["params"] = params
    return {"channel": channel, "binding": await _post(client, "/api/admin/capability-bindings", body)}


def roster_names(body: dict[str, Any]) -> list[str]:
    return [item["name"] for item in body["models"]]


async def wait_for_roster(client: httpx.AsyncClient, condition, *, timeout: float) -> tuple[dict[str, Any], float]:
    """有界轮询 ``/api/models`` 直到条件满足；返回 (最后一次的响应, 等了多少秒)。超时由调用方断言。"""
    deadline = time.monotonic() + timeout
    started = time.monotonic()
    body: dict[str, Any] = {}
    while time.monotonic() < deadline:
        body = (await client.get("/api/models")).json()
        if condition(body):
            return body, time.monotonic() - started
        await asyncio.sleep(0.05)
    return body, time.monotonic() - started


async def run_with_lead_agent_model(monkeypatch, name: str, prompt: str) -> dict[str, Any]:
    """按 run 路径解析模型——``make_lead_agent`` 读的是 overlay 之后的 ``get_app_config()``——再用解析出的模型跑一轮 agent 图。

    工具与中间件打桩：它们与「名册从哪来」无关。模型对象是真的（真实的 provider 客户端，会真的发 HTTP）。
    返回 ``{"model": 解析出的模型对象, "state": agent 图的终态}``。
    """
    import deerflow.tools as tools_module
    from deerflow.agents.factory import create_deerflow_agent
    from deerflow.agents.lead_agent import agent as lead_agent_module
    from deerflow.agents.thread_state import ThreadState

    monkeypatch.setattr(tools_module, "get_available_tools", lambda **kwargs: [])
    monkeypatch.setattr(lead_agent_module, "_build_middlewares", lambda config, model_name, agent_name=None, **kwargs: [])
    monkeypatch.setattr(lead_agent_module, "create_agent", lambda **kwargs: kwargs)
    spec = lead_agent_module.make_lead_agent({"configurable": {"model_name": name, "thinking_enabled": False, "is_plan_mode": False, "subagent_enabled": False}})
    agent = create_deerflow_agent(spec["model"], tools=[], middleware=[], system_prompt="You are a terse assistant.", state_schema=ThreadState)
    state = await agent.ainvoke({"messages": [HumanMessage(content=prompt)]}, config={"recursion_limit": 8}, context={})
    return {"model": spec["model"], "state": state}
