"""库覆名册的挂点与回退包裹层（model-config 批次 1b，harness 侧）。

对应计划验证清单：
- 「overlay 四条路径：ContextVar 冻结、custom 叠加、push 冻结、reload 叠加」
- 「LLM 绑定级回退：产生任何输出之前出错时触发一次、流式中途不切换」

harness 不 import app：这里只验挂点语义与包裹层本身。库 → 名册的物化在
``tests/test_model_config_materialize.py``，lifespan 的时序在 ``tests/test_model_config_registry_clock.py``。
"""

from __future__ import annotations

import json
import os
import sys
import types
from pathlib import Path
from typing import Any

import pytest
import yaml
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, ToolCallChunk
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_openai import ChatOpenAI
from pydantic import Field

from deerflow.config import registry_overlay as ro
from deerflow.config.app_config import (
    AppConfig,
    get_app_config,
    peek_current_app_config,
    pop_current_app_config,
    push_current_app_config,
    reload_app_config,
    reset_app_config,
    set_app_config,
)
from deerflow.config.model_config import ModelConfig
from deerflow.config.sandbox_config import SandboxConfig
from deerflow.models import factory
from deerflow.models.factory import create_chat_model

# ---------------------------------------------------------------------------
# 测试用的聊天模型：按构造参数回放，不触网
# ---------------------------------------------------------------------------


class ScriptedChatModel(BaseChatModel):
    """`fail=True` 时抛 RuntimeError；流式下先吐 `after` 个分片再抛。调用入参记在 `seen` 里。"""

    model: str = ""
    replies: list[str] = Field(default_factory=list)
    fail: bool = False
    # 调用方经 create_chat_model 传下来的按次覆盖参数（用它看回退模型拿到了什么）
    reasoning_effort: str | None = None
    # 正文之前先交出去的首帧：role = 只有 role 没有正文；usage / tool_call / reasoning = 没有正文但带着别的东西
    first_chunk: str = ""
    after: int = 0
    calls: list[str] = Field(default_factory=list)
    seen: list[dict[str, Any]] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def _parts(self) -> list[str]:
        # 每个分片 2 个字
        text = self.replies[0]
        return [text[i : i + 2] for i in range(0, len(text), 2)]

    def _answer(self) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=self.replies[0], response_metadata={"model_name": self.model}))])

    def _lead(self) -> list[AIMessageChunk]:
        if self.first_chunk == "role":
            return [AIMessageChunk(content="")]  # OpenAI 兼容接口的首帧：只有 role、没有正文
        if self.first_chunk == "usage":
            return [AIMessageChunk(content="", usage_metadata={"input_tokens": 3, "output_tokens": 0, "total_tokens": 3})]  # Anthropic 系的首帧：带输入 token 用量
        if self.first_chunk == "tool_call":
            return [AIMessageChunk(content="", tool_call_chunks=[ToolCallChunk(name="f", args="", id="call-1", index=0)])]
        if self.first_chunk == "reasoning":
            return [AIMessageChunk(content="", additional_kwargs={"reasoning_content": "让我想想"})]
        return []

    def _chunks(self) -> list[AIMessageChunk]:
        return [*self._lead(), *(AIMessageChunk(content=part) for part in self._parts())]

    def _generate(self, messages: list[BaseMessage], stop: list[str] | None = None, run_manager: Any = None, **kwargs: Any) -> ChatResult:
        self.calls.append("generate")
        self.seen.append(kwargs)
        if self.fail:
            raise RuntimeError(f"{self.model} unavailable")
        return self._answer()

    async def _agenerate(self, messages: list[BaseMessage], stop: list[str] | None = None, run_manager: Any = None, **kwargs: Any) -> ChatResult:
        self.calls.append("agenerate")
        self.seen.append(kwargs)
        if self.fail:
            raise RuntimeError(f"{self.model} unavailable")
        return self._answer()

    def _stream(self, messages: list[BaseMessage], stop: list[str] | None = None, run_manager: Any = None, **kwargs: Any):
        self.calls.append("stream")
        self.seen.append(kwargs)
        for index, chunk in enumerate(self._chunks()):
            if self.fail and index >= self.after:
                raise RuntimeError(f"{self.model} unavailable")
            yield ChatGenerationChunk(message=chunk)

    async def _astream(self, messages: list[BaseMessage], stop: list[str] | None = None, run_manager: Any = None, **kwargs: Any):
        self.calls.append("astream")
        self.seen.append(kwargs)
        for index, chunk in enumerate(self._chunks()):
            if self.fail and index >= self.after:
                raise RuntimeError(f"{self.model} unavailable")
            yield ChatGenerationChunk(message=chunk)

    def bind_tools(self, tools: Any, *, tool_choice: str | None = None, **kwargs: Any):
        # 真实 provider 会把工具转成线上形态；这里只需把入参原样带进调用
        return self.bind(tools=[str(tool) for tool in tools], tool_choice=tool_choice, **kwargs)


TEST_MODULE = "mc_test_models"


class GenerateOnlyChatModel(BaseChatModel):
    """只实现 ``_generate`` / ``_agenerate`` 的模型（``CodexChatModel`` 就是这种）：没实现流式。

    langchain 的 ``stream()`` / ``astream()`` 靠「子类没覆写 ``_stream`` / ``_astream``」识别出这一点，
    回落到一次性分片；谁覆写了这两个钩子，这层探测就失效。
    """

    model: str = ""
    replies: list[str] = Field(default_factory=lambda: ["主模型的回答"])
    calls: list[str] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "generate-only"

    def _generate(self, messages: list[BaseMessage], stop: list[str] | None = None, run_manager: Any = None, **kwargs: Any) -> ChatResult:
        self.calls.append("generate")
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=self.replies[0]))])

    async def _agenerate(self, messages: list[BaseMessage], stop: list[str] | None = None, run_manager: Any = None, **kwargs: Any) -> ChatResult:
        self.calls.append("agenerate")
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=self.replies[0]))])


@pytest.fixture()
def scripted_model_module(monkeypatch: pytest.MonkeyPatch):
    """把测试模型登记进 ``sys.modules``，名册里就能用类路径 ``mc_test_models:ScriptedChatModel`` 引用它。"""
    module = types.ModuleType(TEST_MODULE)
    module.ScriptedChatModel = ScriptedChatModel  # type: ignore[attr-defined]
    module.GenerateOnlyChatModel = GenerateOnlyChatModel  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, TEST_MODULE, module)


@pytest.fixture()
def clean_overlay():
    ro.clear_overlay_provider()
    ro.clear_fallback_resolver()
    ro.clear_tool_provider()
    reset_app_config()
    yield
    ro.clear_overlay_provider()
    ro.clear_fallback_resolver()
    ro.clear_tool_provider()
    reset_app_config()


def _model(name: str, **extra: Any) -> ModelConfig:
    return ModelConfig(name=name, use=f"{TEST_MODULE}:ScriptedChatModel", model=f"up-{name}", **extra)


def _config(*models: ModelConfig) -> AppConfig:
    return AppConfig(sandbox=SandboxConfig(use="local"), models=list(models))


def _overlay(config: AppConfig) -> AppConfig:
    return config.model_copy(update={"models": [*config.models, _model("db-model")]})


# ---------------------------------------------------------------------------
# overlay 四条返回路径
# ---------------------------------------------------------------------------


def test_without_a_provider_the_config_passes_through_untouched(clean_overlay) -> None:
    custom = _config(_model("m-a"))
    set_app_config(custom)
    assert get_app_config() is custom, "没注入 overlay 时不复制、不改动"


def test_apply_overlay_returns_the_same_object_without_a_provider(clean_overlay) -> None:
    config = _config(_model("m-a"))
    assert ro.apply_overlay(config) is config
    ro.set_overlay_provider(lambda _config: None)
    assert ro.apply_overlay(config) is config, "provider 回 None = 保持原样"


def test_custom_config_gets_the_overlay_without_mutating_the_source(clean_overlay) -> None:
    custom = _config(_model("m-a"))
    set_app_config(custom)
    ro.set_overlay_provider(_overlay)

    overlaid = get_app_config()

    assert [model.name for model in overlaid.models] == ["m-a", "db-model"]
    assert overlaid is not custom and [model.name for model in custom.models] == ["m-a"], "叠加产生新对象，缓存里的原配置不动"


def test_contextvar_override_is_frozen_and_restored_after_pop(clean_overlay) -> None:
    ro.set_overlay_provider(_overlay)
    set_app_config(_config(_model("m-a")))
    frozen = _config(_model("run-scoped"))

    push_current_app_config(frozen)
    try:
        assert get_app_config() is frozen, "run 内冻结：在途 run 不受名册变更影响"
        assert peek_current_app_config() is frozen
    finally:
        pop_current_app_config()

    assert [model.name for model in get_app_config().models] == ["m-a", "db-model"], "弹出后恢复叠加"


def test_reload_paths_apply_the_overlay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_overlay) -> None:
    config_path = tmp_path / "config.yaml"
    extensions_path = tmp_path / "extensions_config.json"
    extensions_path.write_text(json.dumps({"mcpServers": {}, "skills": {}}), encoding="utf-8")

    def write(model_name: str) -> None:
        config_path.write_text(
            yaml.safe_dump(
                {
                    "sandbox": {"use": "deerflow.sandbox.local:LocalSandboxProvider"},
                    "models": [{"name": model_name, "use": "langchain_openai:ChatOpenAI", "model": "gpt-test"}],
                }
            ),
            encoding="utf-8",
        )

    monkeypatch.setenv("DEER_FLOW_CONFIG_PATH", str(config_path))
    monkeypatch.setenv("DEER_FLOW_EXTENSIONS_CONFIG_PATH", str(extensions_path))
    ro.set_overlay_provider(_overlay)

    write("first-model")
    assert [model.name for model in get_app_config().models] == ["first-model", "db-model"], "首次加载走重载路径"

    write("second-model")
    next_mtime = config_path.stat().st_mtime + 5
    os.utime(config_path, (next_mtime, next_mtime))
    assert [model.name for model in get_app_config().models] == ["second-model", "db-model"], "mtime 触发的重载"

    assert [model.name for model in reload_app_config(str(config_path)).models] == ["second-model", "db-model"], "显式 reload"


# ---------------------------------------------------------------------------
# 回退包裹层
# ---------------------------------------------------------------------------


def test_primary_failing_before_any_output_falls_back_once(scripted_model_module, clean_overlay) -> None:
    ro.set_fallback_resolver(lambda name: {"primary": "backup"}.get(name))
    config = _config(
        _model("primary", fail=True, replies=["主模型的回答"]),
        _model("backup", replies=["备用模型的回答"]),
    )

    model = create_chat_model("primary", app_config=config)

    assert isinstance(model, ro.FallbackChatModel)
    result = model.invoke("hi")
    assert result.content == "备用模型的回答"
    assert result.response_metadata["model_name"] == "up-backup", "计费归因跟着真正应答的模型走"
    assert model.primary.calls == ["generate"] and model.fallback.calls == ["generate"], "各一次，不重试"
    assert [m.name for m in config.models] == ["primary", "backup"], "名册本身不被改写"


@pytest.mark.asyncio
async def test_async_invoke_and_stream_fall_back_too(scripted_model_module, clean_overlay) -> None:
    ro.set_fallback_resolver(lambda name: {"primary": "backup"}.get(name))
    config = _config(_model("primary", fail=True), _model("backup", replies=["备用模型的回答"]))
    model = create_chat_model("primary", app_config=config)

    assert (await model.ainvoke("hi")).content == "备用模型的回答"
    assert model.fallback.calls == ["agenerate"], "回退模型走的是异步路径"

    model.fallback.calls.clear()
    chunks = [chunk.content async for chunk in model.astream("hi")]
    assert "".join(chunks) == "备用模型的回答"
    assert model.fallback.calls == ["astream"], "流式回退走的是流式路径"


@pytest.mark.asyncio
async def test_a_generate_only_model_still_streams_through_langchains_fallback_when_wrapped(scripted_model_module, clean_overlay) -> None:
    """主模型没实现流式时，``stream()`` / ``astream()`` 回落成一次性分片——包了回退层也必须如此。

    包裹层自己覆写了 ``_stream`` / ``_astream``，langchain 靠「子类没覆写」做的探测就会把主模型误判成
    「实现了流式」，直接调主模型的 ``_stream``：抛 ``NotImplementedError``，回退模型同样没有流式，兜不住。
    """
    ro.set_fallback_resolver(lambda name: {"primary": "backup"}.get(name))
    config = _config(
        ModelConfig(name="primary", use=f"{TEST_MODULE}:GenerateOnlyChatModel", model="up-primary"),
        ModelConfig(name="backup", use=f"{TEST_MODULE}:GenerateOnlyChatModel", model="up-backup", replies=["备用模型的回答"]),
    )
    model = create_chat_model("primary", app_config=config)
    assert isinstance(model, ro.FallbackChatModel)

    assert "".join(chunk.content for chunk in model.stream("hi")) == "主模型的回答"
    assert model.primary.calls == ["generate"] and model.fallback.calls == []
    assert "".join([chunk.content async for chunk in model.astream("hi")]) == "主模型的回答"
    assert model.primary.calls == ["generate", "agenerate"] and model.fallback.calls == []


@pytest.mark.asyncio
async def test_stream_does_not_switch_once_output_has_started(scripted_model_module, clean_overlay) -> None:
    ro.set_fallback_resolver(lambda name: {"primary": "backup"}.get(name))
    config = _config(_model("primary", fail=True, after=1, replies=["主模型的回答"]), _model("backup", replies=["备用"]))
    model = create_chat_model("primary", app_config=config)

    with pytest.raises(RuntimeError, match="up-primary unavailable"):
        [chunk async for chunk in model.astream("hi")]
    assert model.fallback.calls == [], "已经出字了就不切换：用户看到的是截断，不是换人接着说"

    with pytest.raises(RuntimeError):
        list(model.stream("hi"))
    assert model.fallback.calls == []


@pytest.mark.asyncio
async def test_a_role_only_first_chunk_does_not_count_as_output(scripted_model_module, clean_overlay) -> None:
    """OpenAI 兼容接口的首帧往往只有 role、没有正文：主模型在这之后才出错，用户什么都没看到，回退照常切换。"""
    ro.set_fallback_resolver(lambda name: {"primary": "backup"}.get(name))
    config = _config(_model("primary", fail=True, after=1, first_chunk="role", replies=["主模型的回答"]), _model("backup", replies=["备用"]))
    model = create_chat_model("primary", app_config=config)

    assert "".join(chunk.content for chunk in model.stream("hi")).strip() == "备用"
    streamed = "".join([chunk.content async for chunk in model.astream("hi")])
    assert streamed.strip() == "备用", "异步流式路径同一个判据"


@pytest.mark.parametrize("lead", ["usage", "tool_call", "reasoning"])
def test_a_first_chunk_that_already_carries_something_counts_as_output(scripted_model_module, clean_overlay, lead: str) -> None:
    """首帧虽然没正文，但带着用量 / 工具调用片段 / 推理内容：交出去就收不回，之后出错不切换。

    用量那一条是账：切过去会把两边的用量并进同一条消息，多算一遍。
    """
    ro.set_fallback_resolver(lambda name: {"primary": "backup"}.get(name))
    config = _config(_model("primary", fail=True, after=1, first_chunk=lead, replies=["主模型的回答"]), _model("backup", replies=["备用"]))
    model = create_chat_model("primary", app_config=config)

    with pytest.raises(RuntimeError, match="up-primary unavailable"):
        list(model.stream("hi"))
    assert model.fallback.calls == []


def test_sync_stream_switches_before_the_first_chunk(scripted_model_module, clean_overlay) -> None:
    ro.set_fallback_resolver(lambda name: {"primary": "backup"}.get(name))
    config = _config(_model("primary", fail=True), _model("backup", replies=["备用模型的回答"]))
    model = create_chat_model("primary", app_config=config)

    assert "".join(chunk.content for chunk in model.stream("hi")) == "备用模型的回答"


def test_fallback_failure_is_raised_and_never_hops_twice(scripted_model_module, clean_overlay) -> None:
    ro.set_fallback_resolver(lambda name: {"primary": "backup", "backup": "third"}.get(name))
    config = _config(_model("primary", fail=True), _model("backup", fail=True), _model("third", replies=["第三"]))
    model = create_chat_model("primary", app_config=config)

    with pytest.raises(RuntimeError, match="up-backup unavailable"):
        model.invoke("hi")
    assert isinstance(model.fallback, ScriptedChatModel), "回退模型本身不再包一层（只触发一次）"


def test_mutual_fallback_is_one_hop_not_a_loop(scripted_model_module, clean_overlay) -> None:
    """A→B、B→A 互为备援是合法配置：回退只跳一次，回退模型不再被包一层，不会成环调用。"""
    ro.set_fallback_resolver(lambda name: {"primary": "backup", "backup": "primary"}.get(name))
    config = _config(_model("primary", fail=True), _model("backup", fail=True))
    model = create_chat_model("primary", app_config=config)

    with pytest.raises(RuntimeError, match="up-backup unavailable"):
        model.invoke("hi")
    # 主模型试了 1 次、回退模型试了 1 次，没有再绕回主模型
    assert (model.primary.calls, model.fallback.calls) == (["generate"], ["generate"])
    assert type(model.fallback) is ScriptedChatModel, "回退模型自身不再包一层"

    # 从另一头建也一样：B 的回退是 A，同样只跳一次
    other = create_chat_model("backup", app_config=config)
    assert (other.primary.model, other.fallback.model) == ("up-backup", "up-primary")
    assert type(other.fallback) is ScriptedChatModel


def test_without_a_fallback_the_bare_model_is_returned(scripted_model_module, clean_overlay) -> None:
    ro.set_fallback_resolver(lambda name: None)
    config = _config(_model("primary", replies=["照常回答"]))
    model = create_chat_model("primary", app_config=config)
    assert type(model) is ScriptedChatModel, "没配回退就不包：既有调用方拿到的还是原来的实例"
    assert model.invoke("hi").content == "照常回答"


def test_cancellation_is_not_swallowed(scripted_model_module, clean_overlay) -> None:
    class Interrupted(BaseException):
        pass

    ro.set_fallback_resolver(lambda name: {"primary": "backup"}.get(name))
    config = _config(_model("primary"), _model("backup", replies=["备用"]))
    model = create_chat_model("primary", app_config=config)
    assert isinstance(model, ro.FallbackChatModel)

    def interrupt(*_args: Any, **_kwargs: Any) -> None:
        raise Interrupted

    object.__setattr__(model.primary, "_generate", interrupt)
    with pytest.raises(Interrupted):
        model.invoke("hi")
    assert model.fallback.calls == [], "取消 / 中断不是「出错」，不触发回退"


def test_a_broken_fallback_does_not_take_down_the_primary(scripted_model_module, clean_overlay, caplog: pytest.LogCaptureFixture) -> None:
    ro.set_fallback_resolver(lambda name: "ghost" if name == "primary" else None)
    config = _config(_model("primary", replies=["照常回答"]))
    with caplog.at_level("ERROR"):
        model = create_chat_model("primary", app_config=config)
    assert type(model) is ScriptedChatModel and model.invoke("hi").content == "照常回答"
    assert any("ghost" in record.getMessage() for record in caplog.records), "回退建不起来要留日志"


def test_bound_tools_and_call_kwargs_reach_the_primary(scripted_model_module, clean_overlay) -> None:
    ro.set_fallback_resolver(lambda name: {"primary": "backup"}.get(name))
    config = _config(_model("primary", fail=True), _model("backup", replies=["备用"]))
    model = create_chat_model("primary", app_config=config)
    assert isinstance(model, ro.FallbackChatModel)

    model.bind_tools([{"type": "function", "function": {"name": "f"}}], tool_choice="auto", temperature=0.3).invoke("hi")
    model.bind(temperature=0.1).invoke("hi")

    tools, choice, temperature = (model.fallback.seen[0] or {}).get("tools"), model.fallback.seen[0].get("tool_choice"), model.fallback.seen[0].get("temperature")
    assert tools == ["{'type': 'function', 'function': {'name': 'f'}}"], "绑定参数原样带到真正发请求的模型"
    assert (choice, temperature) == ("auto", 0.3)
    assert model.fallback.seen[1].get("temperature") == 0.1


def test_a_fallback_from_another_tool_wire_family_is_not_wrapped(scripted_model_module, clean_overlay, caplog) -> None:
    """带工具调用的回退是把主模型 ``bind_tools`` 转好的参数原样交给回退模型：OpenAI 形态 ↔ 别的形态互转不了。
    这种回退不包装，记 warning，主模型照常运行（配坏的回退不该让主模型也用不了）。"""
    ro.set_fallback_resolver(lambda name: {"primary": "backup"}.get(name))
    config = _config(ModelConfig(name="primary", use="langchain_openai:ChatOpenAI", model="gpt-x", api_key="sk-fake-1"), _model("backup", replies=["备用"]))

    model = create_chat_model("primary", app_config=config)

    assert not isinstance(model, ro.FallbackChatModel), "工具线上形态不同：不包装"
    assert type(model).__name__ == "ChatOpenAI"
    assert "不启用回退" in caplog.text


def test_an_incompatible_fallback_is_judged_before_it_is_built(scripted_model_module, clean_overlay, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """工具线上形态按类路径就判得出「不同」：这种回退不必建出来——它建不起来的时候，会先记一条误导性的
    「回退模型构建失败」，然后才是「形态不同」。"""
    built: list[str | None] = []
    real = factory.create_chat_model

    def spy(name=None, *args, **kwargs):
        built.append(name)
        return real(name, *args, **kwargs)

    monkeypatch.setattr(factory, "create_chat_model", spy)
    ro.set_fallback_resolver(lambda name: {"primary": "backup"}.get(name))
    config = _config(ModelConfig(name="primary", use="langchain_openai:ChatOpenAI", model="gpt-x", api_key="sk-fake-1"), _model("backup", replies=["备用"]))

    with caplog.at_level("WARNING"):
        model = create_chat_model("primary", app_config=config)

    assert not isinstance(model, ro.FallbackChatModel)
    assert built == [], "形态不同的回退没有被建出来"
    assert "不启用回退" in caplog.text and "构建失败" not in caplog.text


def test_the_fallback_model_is_not_built_with_tracing_callbacks(scripted_model_module, clean_overlay, monkeypatch: pytest.MonkeyPatch) -> None:
    """包裹层只调回退模型的私有钩子：挂在它实例上的 tracing 回调永远不触发，建它的时候不必再挂一遍。"""
    tracing: list[bool] = []
    real = factory.create_chat_model

    def spy(name=None, *args, attach_tracing=True, **kwargs):
        tracing.append(attach_tracing)
        return real(name, *args, attach_tracing=attach_tracing, **kwargs)

    monkeypatch.setattr(factory, "create_chat_model", spy)
    ro.set_fallback_resolver(lambda name: {"primary": "backup"}.get(name))
    config = _config(_model("primary"), _model("backup", replies=["备用"]))

    model = create_chat_model("primary", app_config=config, attach_tracing=True)

    assert isinstance(model, ro.FallbackChatModel)
    assert tracing == [False], "回退模型不挂 tracing（主模型不经过这个 spy，它照常挂）"


def test_openai_family_fallbacks_across_different_classes_are_still_wrapped(scripted_model_module, clean_overlay) -> None:
    """360（PatchedChatOpenAI）回退到 DeepSeek（PatchedChatDeepSeek）是最常见的组合：两个类不同，
    但都是 OpenAI chat 形态（BaseChatOpenAI 的子类），工具参数通用。"""
    ro.set_fallback_resolver(lambda name: {"primary": "backup"}.get(name))
    config = _config(
        ModelConfig(name="primary", use="deerflow.models.patched_openai:PatchedChatOpenAI", model="up-primary", api_key="sk-fake-1"),
        ModelConfig(name="backup", use="deerflow.models.patched_deepseek:PatchedChatDeepSeek", model="up-backup", api_key="sk-fake-2"),
    )

    assert isinstance(create_chat_model("primary", app_config=config), ro.FallbackChatModel)


def test_trace_params_follow_the_primary(scripted_model_module, clean_overlay) -> None:
    ro.set_fallback_resolver(lambda name: {"primary": "backup"}.get(name))
    config = _config(_model("primary"), _model("backup"))
    model = create_chat_model("primary", app_config=config)

    assert isinstance(model, ro.FallbackChatModel)
    assert model._get_ls_params()["ls_model_name"] == "up-primary"
    # 错误处理中间件按 model_name → model → 类名的顺序报模型身份：包裹层必须把这两个属性原样转发
    assert model.model == "up-primary" and model.model_name == getattr(model.primary, "model_name", None)
    assert model.profile == model.primary.profile, "create_agent 读 model.profile 判断结构化输出能力"
    assert model._serialized is model.primary._serialized, "追踪里报的序列化形态是主模型的"


def test_run_lifecycle_fires_once_per_logical_call(scripted_model_module, clean_overlay) -> None:
    class Counter(BaseCallbackHandler):
        def __init__(self) -> None:
            self.starts = 0
            self.ends = 0

        def on_chat_model_start(self, *args: Any, **kwargs: Any) -> None:
            self.starts += 1

        def on_llm_end(self, *args: Any, **kwargs: Any) -> None:
            self.ends += 1

    ro.set_fallback_resolver(lambda name: {"primary": "backup"}.get(name))
    config = _config(_model("primary", fail=True), _model("backup", replies=["备用"]))
    model = create_chat_model("primary", app_config=config)
    counter = Counter()

    model.invoke("hi", config={"callbacks": [counter]})

    assert (counter.starts, counter.ends) == (1, 1), "一次逻辑调用只发一次 start / end：用量不会被重复计数"


def test_the_fallback_gets_the_callers_unmodified_kwargs(scripted_model_module, clean_overlay) -> None:
    """主模型按自己的能力摘掉的调用参数不该连带扣在回退模型身上：回退支不支持什么由回退自己决定。"""
    ro.set_fallback_resolver(lambda name: {"primary": "backup"}.get(name))
    # 主模型不支持 reasoning_effort → create_chat_model 会把它从调用参数里摘掉
    config = _config(_model("primary", fail=True, supports_reasoning_effort=False), _model("backup", replies=["备用"], supports_reasoning_effort=True))

    model = create_chat_model("primary", app_config=config, reasoning_effort="high")

    assert isinstance(model, ro.FallbackChatModel)
    assert model.primary.reasoning_effort is None, "主模型不支持：主模型自己不带"
    assert model.fallback.reasoning_effort == "high", "回退模型支持：调用方显式给的参数要在，不继承主模型的裁剪"


def test_a_transient_class_lookup_failure_is_not_cached_forever(clean_overlay, monkeypatch: pytest.MonkeyPatch) -> None:
    """类路径一时解析不出来（循环导入 / 模块暂时不可导入）只影响这一次：不能把「判不了」永久缓存成「兼容」。"""
    import deerflow.reflection as reflection

    real_resolve = reflection.resolve_class
    attempts = {"count": 0}

    real_classes = {"mc_flaky_models:ChatOpenAI": ChatOpenAI, "mc_flaky_models:ScriptedChatModel": ScriptedChatModel}

    def flaky(path: str, base: type):
        if path not in real_classes:
            return real_resolve(path, base)
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise ImportError("module temporarily unavailable")
        return real_classes[path]

    monkeypatch.setattr(reflection, "resolve_class", flaky)
    openai_path, other_path = "mc_flaky_models:ChatOpenAI", "mc_flaky_models:ScriptedChatModel"

    assert ro.fallback_uses_are_compatible(openai_path, other_path) is True, "第一次解析失败：判不了就不拦"
    assert ro.fallback_uses_are_compatible(openai_path, other_path) is False, "解析恢复后要按真实形态判"


# ---------------------------------------------------------------------------
# 工具挂载挂点
# ---------------------------------------------------------------------------


def test_the_tool_provider_hook_is_set_and_cleared_symmetrically(clean_overlay) -> None:
    """harness 只认「有没有注入」：注入了就把 groups 交出去、把清单原样给挂载点；清掉之后是空，不是报错。"""
    seen: list[list[str] | None] = []

    def provider(groups):
        seen.append(groups)
        return ["web_search"] if groups is None or "web" in groups else []

    assert ro.registry_tools(["web"]) == [], "没注入：零开销的空清单"
    ro.set_tool_provider(provider)
    try:
        assert ro.registry_tools(["web"]) == ["web_search"]
        assert ro.registry_tools(["file:read"]) == [] and seen == [["web"], ["file:read"]]
    finally:
        ro.clear_tool_provider()
    assert ro.registry_tools(None) == [] and len(seen) == 2
