"""管理员加一条对话模型 → 实际 run 走通：真实付费上游（opt-in）。

计划：docs/plans/2026-12-08-model-config-plan.md 验证清单「管理员加一条 LLM → 实际 run 走通
（RUN_LIVE=1，live marker）」。与 ``test_model_config_run_e2e.py`` 是同一条路径，只把上游换成真的：
管理员在管理端加的模型，经名册时钟物化后，由真实 provider 客户端带着库里的凭据真调一次上游。

默认整文件跳过。要跑（OpenAI 兼容的上游，Bearer 鉴权）：

    RUN_LIVE=1 MC_LIVE_BASE_URL=https://…/v1 MC_LIVE_MODEL=<上游模型 id> MC_LIVE_API_KEY=<key> \\
        cd backend && PYTHONPATH=. uv run pytest tests/test_model_config_live.py -q

花费：整条用例只发一次 ``chat/completions``（``max_tokens=16``），其余步骤不打上游。
绑定的「高级参数」里按 360 的思考型模型关掉了思考（``when_thinking_disabled``）：实测 360 的 qwen3.8-flash
默认开思考，16 个输出 token 全花在推理上、回话是空串。指向不接受 ``extra_body.thinking`` 的上游时把这一项去掉。
密钥只经环境变量进来（渠道凭据是 env 引用）：用例不读值、不打印。
"""

from __future__ import annotations

import importlib
import os

import pytest
from _model_config_run_helpers import DEFAULT_USE, add_llm_through_admin_api, admin_client, make_gateway_app, patch_runtime, roster_names, run_with_lead_agent_model, wait_for_roster, write_startup_config

from app.gateway.model_config import registry_clock
from deerflow.config.app_config import reset_app_config, set_app_config

REQUIRED_ENV = ("MC_LIVE_BASE_URL", "MC_LIVE_MODEL", "MC_LIVE_API_KEY")

_skip_reason = None
if os.environ.get("RUN_LIVE", "").lower() not in ("1", "true"):
    _skip_reason = "Live model-config run is opt-in — set RUN_LIVE=1 (one real paid chat call)"
elif not all(os.environ.get(name) for name in REQUIRED_ENV):
    _skip_reason = "RUN_LIVE=1 set but MC_LIVE_BASE_URL / MC_LIVE_MODEL / MC_LIVE_API_KEY are not all set"
if _skip_reason:
    pytest.skip(_skip_reason, allow_module_level=True)

pytestmark = pytest.mark.live


@pytest.mark.asyncio
async def test_live_run_uses_an_llm_added_in_the_console(tmp_path, monkeypatch: pytest.MonkeyPatch, record_property) -> None:
    from app.gateway.app import lifespan

    base_url, model = os.environ["MC_LIVE_BASE_URL"], os.environ["MC_LIVE_MODEL"]
    # seed 的那条是系统默认，指向一个必定连不上的端点：run 若回落到它只可能失败——跑通就说明用的是管理端加的那条
    startup_config = write_startup_config(tmp_path, monkeypatch, {"name": "m-seed", "use": DEFAULT_USE, "model": "up-seed", "base_url": "http://127.0.0.1:9/v1"}, seed_key_env="MC_LIVE_SEED_KEY")
    patch_runtime(importlib.import_module("app.gateway.app"), tmp_path, monkeypatch, startup_config)

    app = make_gateway_app()
    set_app_config(startup_config)
    try:
        async with lifespan(app):
            async with admin_client(app) as client:
                # 思考型模型默认把输出预算花在推理上：360 的 qwen3.8-flash 实测 max_tokens=16 时回话是空串。
                # 这里按生产 config.yaml 给这个模型的口径显式关思考——走的是管理端「高级参数」，与管理员在控制台里能做的一致。
                params = {"max_tokens": 16, "when_thinking_disabled": {"extra_body": {"thinking": {"type": "disabled"}}, "reasoning_effort": "minimal"}}
                await add_llm_through_admin_api(client, name="m-live", model=model, base_url=base_url, credential={"source": "env", "env_var": "MC_LIVE_API_KEY"}, params=params)

                seen, waited = await wait_for_roster(client, lambda body: "m-live" in roster_names(body), timeout=registry_clock.POLL_SECONDS * 2)
                assert roster_names(seen) == ["m-seed", "m-live"], f"等了 {waited:.2f}s，/api/models 仍不见新模型"

                run = await run_with_lead_agent_model(monkeypatch, "m-live", "Reply with exactly: LIVE_OK")

                assert (run["model"].model_name, run["model"].openai_api_base.rstrip("/")) == (model, base_url.rstrip("/"))
                reply = run["state"]["messages"][-1].content
                assert isinstance(reply, str) and reply.strip(), "真实上游要有回话"
                # 上游回报的用量随用例属性落进 JUnit XML，把这一次调用的花费记进 changelog 时用；上游没回也不算失败
                record_property("live_usage", run["state"]["messages"][-1].usage_metadata)
                last = run["state"]["messages"][-1]
                record_property("live_reply", {"chars": len(reply), "finish_reason": last.response_metadata.get("finish_reason"), "has_reasoning_content": bool(last.additional_kwargs.get("reasoning_content"))})
    finally:
        reset_app_config()
