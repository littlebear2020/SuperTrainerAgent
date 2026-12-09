"""库覆名册在 harness 侧的挂点，以及对话模型的绑定级回退包裹层。

harness 不 import app：app 层在 lifespan 里把实现注入进来（overlay provider / 回退解析器 / 工具清单），停机或
回滚时清掉。读侧——``get_app_config`` 的返回路径与 ``create_chat_model``——都是同步路径，只读
进程内的注入物，永不触库、永不 await；快照的构建与原子替换在 app 层（registry_clock / materialize）。

四条返回路径的语义（计划「运行时物化」）：

- ``_current_app_config``（ContextVar）与 ``push/peek_current_app_config``：**不叠加**，run 内冻结；
- ``_app_config_is_custom``（测试注入）：**叠加**；
- 文件重载路径与 ``reload_app_config()``：**叠加**。
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from langchain.chat_models import BaseChatModel
from langchain_core.messages import AIMessageChunk, BaseMessage
from langchain_core.outputs import ChatResult
from langchain_core.tools import BaseTool

if TYPE_CHECKING:
    from deerflow.config.app_config import AppConfig

logger = logging.getLogger(__name__)

# ── overlay 挂点 ────────────────────────────────────────────────────────────

#: 把一份配置覆成名册取自库的配置；回 ``None`` 表示保持原样。
OverlayProvider = Callable[["AppConfig"], "AppConfig | None"]

_overlay_provider: OverlayProvider | None = None


def set_overlay_provider(provider: OverlayProvider) -> None:
    global _overlay_provider
    _overlay_provider = provider


def clear_overlay_provider() -> None:
    global _overlay_provider
    _overlay_provider = None


def apply_overlay(config: AppConfig) -> AppConfig:
    """读侧唯一的入口：没注入 provider 时原样返回（零开销），注入了就交给它。自身不触库、不 await。"""
    provider = _overlay_provider
    if provider is None:
        return config
    return provider(config) or config


# ── 工具挂载挂点 ────────────────────────────────────────────────────────────

#: 给 harness 挂载点（``deerflow.tools.tools.get_available_tools``）的工具清单：入参是它的 ``groups``。
ToolProvider = Callable[["list[str] | None"], "list[BaseTool]"]

_tool_provider: ToolProvider | None = None


def set_tool_provider(provider: ToolProvider) -> None:
    global _tool_provider
    _tool_provider = provider


def clear_tool_provider() -> None:
    global _tool_provider
    _tool_provider = None


def registry_tools(groups: list[str] | None) -> list[BaseTool]:
    """挂载点读的唯一入口：没注入时是空（零开销）。挂上来的工具按名字顶掉 ``tools`` 段里的同名工具。"""
    provider = _tool_provider
    return list(provider(groups)) if provider is not None else []


# ── 绑定级回退 ──────────────────────────────────────────────────────────────

#: 名册注册名 → 回退绑定的注册名；回 ``None`` = 这条绑定没配回退。
FallbackResolver = Callable[[str], "str | None"]

_fallback_resolver: FallbackResolver | None = None
#: 正在构建回退模型：回退模型自身不再包一层，保证只触发一次（A→B、B→C 时 A 只回退到 B）。
_building_fallback: ContextVar[bool] = ContextVar("deerflow_building_model_fallback", default=False)


def set_fallback_resolver(resolver: FallbackResolver) -> None:
    global _fallback_resolver
    _fallback_resolver = resolver


def clear_fallback_resolver() -> None:
    global _fallback_resolver
    _fallback_resolver = None


# ── 回退的可用性判据：工具线上形态 ──────────────────────────────────────────


def _tool_wire_family(cls: type) -> str:
    """模型类的「工具线上形态」。带工具调用的回退是把主模型 ``bind_tools`` 转好的参数**原样**交给回退模型，
    形态不同时回退侧解析不了工具。OpenAI chat 家族（``BaseChatOpenAI`` 的子类：OpenAI / DeepSeek / vLLM /
    Mindie …）同属一种形态；其余按「直接继承 BaseChatModel 的那个类」算。"""
    from langchain_openai.chat_models.base import BaseChatOpenAI

    if issubclass(cls, BaseChatOpenAI):
        return "openai"
    for klass in cls.__mro__:
        if BaseChatModel in klass.__bases__:
            return f"{klass.__module__}.{klass.__name__}"
    return f"{cls.__module__}.{cls.__name__}"


#: 类路径 → 工具线上形态。只缓存解析成功的：一时解析不出来（循环导入、模块暂时不可导入）
#: 不该被永久记成「判不了」——那等于把一条配坏的回退永远按兼容放行
_wire_families: dict[str, str] = {}


def _tool_wire_family_of_use(use: str) -> str | None:
    """类路径 → 工具线上形态；解析不出来返回 None（不替管理员下结论，运行时的包裹层会再判一次）。"""
    if use in _wire_families:
        return _wire_families[use]
    try:
        from deerflow.reflection import resolve_class

        family = _tool_wire_family(resolve_class(use, BaseChatModel))
    except Exception:
        return None
    _wire_families[use] = family
    return family


def fallback_uses_are_compatible(primary_use: str, target_use: str) -> bool:
    """两条模型条目之间能不能配回退：工具线上形态要一致。任一类解析不出来时按兼容处理（判不了就不拦）。"""
    primary, target = _tool_wire_family_of_use(primary_use), _tool_wire_family_of_use(target_use)
    return primary is None or target is None or primary == target


def wrap_with_fallback(
    model: BaseChatModel,
    name: str,
    *,
    thinking_enabled: bool,
    app_config: AppConfig,
    kwargs: dict[str, Any],
) -> BaseChatModel:
    """``create_chat_model`` 末尾的唯一钩子：这条绑定配了回退才包，否则原样返回。

    回退模型建不起来（目标被停用、类路径失效）时记 error 并让主模型照常运行——
    一个配坏的回退不该让主模型也用不了。
    """
    resolver = _fallback_resolver
    if resolver is None or _building_fallback.get():
        return model
    target = resolver(name)
    if not target or target == name:
        return model

    # 先按类路径判工具线上形态：判得出「不同」就不必把回退模型建出来——它建不起来的时候，会先记一条
    # 误导性的「回退模型构建失败」。判不了（类路径一时解析不出来）留给建完之后按实例的那一道判定
    primary_entry, target_entry = app_config.get_model_config(name), app_config.get_model_config(target)
    if primary_entry is not None and target_entry is not None and not fallback_uses_are_compatible(primary_entry.use, target_entry.use):
        logger.warning("model-config: 模型 %s 的回退模型 %s 工具调用形态不同，不启用回退（%s 将照常运行）", name, target, name)
        return model

    token = _building_fallback.set(True)
    try:
        # 延迟导入：factory 在模块导入期 import 本模块
        from deerflow.models.factory import create_chat_model

        # 回退模型不挂 tracing：包裹层只调它的私有钩子，挂在它实例上的回调永远不触发
        fallback = create_chat_model(target, thinking_enabled=thinking_enabled, app_config=app_config, attach_tracing=False, **kwargs)
    except Exception:
        logger.exception("model-config: 模型 %s 的回退模型 %s 构建失败，%s 将不带回退运行", name, target, name)
        return model
    finally:
        _building_fallback.reset(token)
    if _tool_wire_family(type(model)) != _tool_wire_family(type(fallback)):
        # 工具参数的线上形态由主模型的类决定，回退模型解析不了：这种回退配了也切不过去，不包装
        logger.warning("model-config: 模型 %s 的回退模型 %s 工具调用形态不同，不启用回退（%s 将照常运行）", name, target, name)
        return model
    logger.debug("model-config: 模型 %s 配置了回退 → %s", name, target)
    return FallbackChatModel(
        primary=model,
        fallback=fallback,
        primary_name=name,
        fallback_name=target,
        # 运行生命周期由本层的外层 generate / astream 统一发：回调、标签、限速器、缓存要跟着搬到这一层
        callbacks=model.callbacks,
        tags=model.tags,
        metadata=model.metadata,
        verbose=model.verbose,
        rate_limiter=model.rate_limiter,
        cache=getattr(model, "cache", None),
        disable_streaming=model.disable_streaming,
        # create_agent 读 model.profile 判断结构化输出能力：带主模型的
        profile=getattr(model, "profile", None),
    )


class FallbackChatModel(BaseChatModel):
    """绑定级回退：主模型在**产生任何输出之前**出错时，换回退模型重试一次；流式已出字后不切换。

    是 ``BaseChatModel`` 的子类而不是 ``with_fallbacks`` 返回的 RunnableBinding：``create_agent`` 对
    模型有 ``isinstance(model, BaseChatModel)`` 检查，并读 ``model.profile`` / ``model_name``。

    运行生命周期（``on_chat_model_start`` / ``on_llm_new_token`` / ``on_llm_end``）由外层
    ``generate`` / ``astream`` 统一发，这里只把私有钩子转发给主模型——一次逻辑调用只发一次
    start / end，用量不会被重复计数；真正应答的模型名在响应的 ``response_metadata`` 里，计费归因跟着它走。
    """

    primary: BaseChatModel
    fallback: BaseChatModel
    primary_name: str = ""
    fallback_name: str = ""

    # ``model_name`` / ``model`` 是 provider 类自己的字段（BaseChatModel 上没有）：这里用属性转发，
    # 读的人（错误处理中间件）看到的主模型身份不变。``profile`` 则是 BaseChatModel 的真实字段，
    # 同名属性会被 pydantic 的字段机制盖掉，只能经构造参数带过来（见 wrap_with_fallback）
    @property
    def model_name(self) -> str | None:
        return getattr(self.primary, "model_name", None)

    @property
    def model(self) -> str | None:
        return getattr(self.primary, "model", None)

    @property
    def _serialized(self) -> dict[str, Any]:
        # on_chat_model_start 报给追踪的序列化形态：报主模型的，不把 primary / fallback 整个对象倒进去
        return self.primary._serialized

    @property
    def _llm_type(self) -> str:
        return getattr(self.primary, "_llm_type", "fallback")

    def _get_ls_params(self, stop: Sequence[str] | None = None, **kwargs: Any) -> dict[str, Any]:
        # 追踪元数据按主模型报（provider / 模型名 / 温度），否则 trace 里全是一个叫 Fallback 的模型
        return self.primary._get_ls_params(stop=stop, **kwargs)

    def _streaming_disabled(self, **kwargs: Any) -> bool:
        return self.primary._streaming_disabled(**kwargs)

    def _should_stream(self, *, async_api: bool, run_manager: Any = None, **kwargs: Any) -> bool:
        # langchain 靠「子类没覆写 _stream / _astream」判断模型有没有实现流式。本层覆写了这两个钩子，
        # 不转发的话主模型会被一律当成「已实现」，没实现流式的主模型（如 CodexChatModel）在 stream() 里
        # 直接抛 NotImplementedError。探测一律按主模型答
        return self.primary._should_stream(async_api=async_api, run_manager=run_manager, **kwargs)

    def _should_use_protocol_streaming(self, *, async_api: bool, run_manager: Any = None, **kwargs: Any) -> bool:
        # 同上：v2 事件路径也按「本类覆写了 _stream / _astream」判断有没有事件源
        return self.primary._should_use_protocol_streaming(async_api=async_api, run_manager=run_manager, **kwargs)

    def bind_tools(self, tools: Sequence[Any], *, tool_choice: str | None = None, **kwargs: Any):
        # 工具的线上形态由主模型的类决定：借它的 bind_tools 转一遍，再把转好的参数绑回本层
        return self.bind(**self.primary.bind_tools(tools, tool_choice=tool_choice, **kwargs).kwargs)

    def with_structured_output(self, schema: Any, *, include_raw: bool = False, **kwargs: Any):
        # 结构化输出没有「产生输出之前」可判断，不套回退，直接用主模型
        return self.primary.with_structured_output(schema, include_raw=include_raw, **kwargs)

    def get_num_tokens(self, text: str) -> int:
        return self.primary.get_num_tokens(text)

    @staticmethod
    def _carries_output(chunk: AIMessageChunk) -> bool:
        """这一片里有没有「交出去就收不回」的东西：正文、工具调用片段、推理内容、用量。

        OpenAI 兼容接口的首帧往往只有 role、没有正文——用户什么都没看到，主模型在这之后出错照样可以换
        回退模型。用量也算输出：Anthropic 系的首帧就带输入 token，切过去会把两边的用量并进同一条消息、
        多算一遍。

        这依赖一个假设：用量只出现在首帧（Anthropic 系）或尾帧（OpenAI 兼容接口的 ``include_usage``）。
        哪家网关要是每一帧都带用量，首帧之后就不会再切换——命中下降，但不会误切。实测到这种帧形态时
        在这里补一笔。
        """
        try:
            if chunk.content or chunk.usage_metadata or getattr(chunk, "tool_call_chunks", None):
                return True
            return bool(chunk.additional_kwargs.get("reasoning_content"))
        except Exception:
            # 判不了就按「已经输出」处理：调用点在 try 里，这里抛出去会被当成主模型出错而触发切换
            return True

    def _switched(self, exc: Exception, path: str) -> None:
        logger.warning("model-config: 模型 %s 在产生输出前出错（%s，%s），已切换到回退模型 %s", self.primary_name, type(exc).__name__, path, self.fallback_name)

    def _generate(self, messages: list[BaseMessage], stop: Sequence[str] | None = None, run_manager: Any = None, **kwargs: Any) -> ChatResult:
        try:
            return self.primary._generate(messages, stop=stop, run_manager=run_manager, **kwargs)
        except Exception as exc:
            self._switched(exc, "generate")
        return self.fallback._generate(messages, stop=stop, run_manager=run_manager, **kwargs)

    async def _agenerate(self, messages: list[BaseMessage], stop: Sequence[str] | None = None, run_manager: Any = None, **kwargs: Any) -> ChatResult:
        try:
            return await self.primary._agenerate(messages, stop=stop, run_manager=run_manager, **kwargs)
        except Exception as exc:
            self._switched(exc, "agenerate")
        return await self.fallback._agenerate(messages, stop=stop, run_manager=run_manager, **kwargs)

    def _stream(self, messages: list[BaseMessage], stop: Sequence[str] | None = None, run_manager: Any = None, **kwargs: Any):
        emitted = False
        try:
            for chunk in self.primary._stream(messages, stop=stop, run_manager=run_manager, **kwargs):
                if self._carries_output(chunk.message):
                    emitted = True
                yield chunk
            return
        except Exception as exc:
            # 已经有分片交出去了就不切换：用户看到的是截断，不能换一个人接着说
            if emitted:
                raise
            self._switched(exc, "stream")
        yield from self.fallback._stream(messages, stop=stop, run_manager=run_manager, **kwargs)

    async def _astream(self, messages: list[BaseMessage], stop: Sequence[str] | None = None, run_manager: Any = None, **kwargs: Any):
        emitted = False
        try:
            async for chunk in self.primary._astream(messages, stop=stop, run_manager=run_manager, **kwargs):
                if self._carries_output(chunk.message):
                    emitted = True
                yield chunk
            return
        except Exception as exc:
            if emitted:
                raise
            self._switched(exc, "astream")
        async for chunk in self.fallback._astream(messages, stop=stop, run_manager=run_manager, **kwargs):
            yield chunk


__all__ = [
    "FallbackChatModel",
    "FallbackResolver",
    "OverlayProvider",
    "ToolProvider",
    "apply_overlay",
    "clear_fallback_resolver",
    "clear_overlay_provider",
    "clear_tool_provider",
    "fallback_uses_are_compatible",
    "registry_tools",
    "set_fallback_resolver",
    "set_overlay_provider",
    "set_tool_provider",
    "wrap_with_fallback",
]
