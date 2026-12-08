"""管理员加一条对话模型 → 实际 run 走通（批次 1b 行为级；上游换成进程内的假服务）。

计划：docs/plans/pending/2026-12-08-model-config-plan.md 验证清单「管理员加一条 LLM → 实际 run 走通」。
那条清单的付费真调版本是 ``test_model_config_live.py``（opt-in）。这里只把**上游**换成假的，
其余全是真的：管理端 HTTP 写入口（含 CSRF）→ 审计 → 名册时钟（真实的 3 秒周期，不改 POLL_SECONDS）
→ overlay → run 路径上的模型解析（``make_lead_agent``）→ 真实 provider 客户端的真实 HTTP 调用
（带库里存的加密凭据）→ 真实的 agent 图跑完一轮。

测试里的密钥值都是现场生成的占位串；假上游只监听 127.0.0.1。
"""

from __future__ import annotations

import asyncio
import importlib
import json
import secrets as pysecrets
from typing import Any

import pytest
from _model_config_run_helpers import DEFAULT_USE, add_llm_through_admin_api, admin_client, make_gateway_app, patch_runtime, roster_names, run_with_lead_agent_model, wait_for_roster, write_startup_config

from app.gateway.model_config import registry_clock
from deerflow.config.app_config import reset_app_config, set_app_config

REPLY = "pong from fake upstream"


class _FakeUpstream:
    """进程内的假 chat/completions 服务：记下每个请求的路径、鉴权头与请求体，回一句固定的话。"""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self._server: asyncio.AbstractServer | None = None

    @property
    def base_url(self) -> str:
        host, port = self._server.sockets[0].getsockname()[:2]  # type: ignore[union-attr]
        return f"http://{host}:{port}/v1"

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        method, path, _ = (await reader.readline()).decode("latin-1").split(" ")
        headers: dict[str, str] = {}
        while True:
            line = await reader.readline()
            if line in (b"\r\n", b"\n", b""):
                break
            name, _, value = line.decode("latin-1").partition(":")
            headers[name.strip().lower()] = value.strip()
        raw_body = await reader.readexactly(int(headers.get("content-length", "0")))
        body = json.loads(raw_body) if raw_body else {}
        self.requests.append({"method": method, "path": path, "authorization": headers.get("authorization"), "body": body})

        if body.get("stream"):
            head = "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
            data = b"".join(f"data: {json.dumps(chunk)}\n\n".encode() for chunk in _stream_chunks(body.get("model"))) + b"data: [DONE]\n\n"
        else:
            head = "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            data = json.dumps(_completion(body.get("model"))).encode()
        writer.write(head.encode("latin-1") + f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode("latin-1") + data)
        await writer.drain()
        writer.close()


def _usage() -> dict[str, int]:
    return {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7}


def _completion(model: Any) -> dict[str, Any]:
    return {"id": "chatcmpl-fake", "object": "chat.completion", "created": 1700000000, "model": model, "choices": [{"index": 0, "message": {"role": "assistant", "content": REPLY}, "finish_reason": "stop"}], "usage": _usage()}


def _stream_chunks(model: Any) -> list[dict[str, Any]]:
    base = {"id": "chatcmpl-fake", "object": "chat.completion.chunk", "created": 1700000000, "model": model}
    return [
        {**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}]},
        {**base, "choices": [{"index": 0, "delta": {"content": REPLY}, "finish_reason": None}]},
        {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}], "usage": _usage()},
    ]


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_an_llm_added_in_the_console_is_used_by_a_real_run(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.gateway.app import lifespan

    upstream = _FakeUpstream()
    await upstream.start()
    monkeypatch.setenv("CREDENTIAL_ENCRYPTION_KEY", pysecrets.token_hex(32))
    secret = "sk-fake-" + pysecrets.token_hex(12)
    # yaml 名册只有一条模型（seed 的来源），也指向假上游：它是系统默认，请求一个不认识的注册名时会回落到它
    startup_config = write_startup_config(tmp_path, monkeypatch, {"name": "m-seed", "use": DEFAULT_USE, "model": "up-seed", "base_url": upstream.base_url}, seed_key_env="MC_RUN_E2E_SEED_KEY")
    patch_runtime(importlib.import_module("app.gateway.app"), tmp_path, monkeypatch, startup_config)

    app = make_gateway_app()
    set_app_config(startup_config)
    try:
        async with lifespan(app):
            async with admin_client(app) as client:
                first = (await client.get("/api/models")).json()
                assert first["registry_source"] == "db" and roster_names(first) == ["m-seed"]

                await add_llm_through_admin_api(client, name="m-added", model="up-added", base_url=upstream.base_url, credential={"source": "encrypted", "secret": secret})

                # 写库之后不发请求、不重启：名册时钟按真实的 3 秒周期把新模型物化出来
                seen, waited = await wait_for_roster(client, lambda body: "m-added" in roster_names(body), timeout=registry_clock.POLL_SECONDS * 2)
                assert roster_names(seen) == ["m-seed", "m-added"], f"等了 {waited:.2f}s，/api/models 仍不见新模型"
                assert waited <= registry_clock.POLL_SECONDS + 1.5, f"等了 {waited:.2f}s：超过一个轮询周期"
                assert upstream.requests == [], "物化只读库，不碰上游"

                run = await run_with_lead_agent_model(monkeypatch, "m-added", "ping")

                assert run["state"]["messages"][-1].content == REPLY
                assert (run["model"].model_name, run["model"].openai_api_base) == ("up-added", upstream.base_url), "run 解析出的是管理端加的那条：上游模型与端点都对得上"
                (request,) = upstream.requests
                assert (request["method"], request["path"]) == ("POST", "/v1/chat/completions")
                assert request["authorization"] == f"Bearer {secret}", "用的是管理员存进库里的那条加密凭据"
                assert request["body"]["model"] == "up-added"
    finally:
        reset_app_config()
        await upstream.stop()
