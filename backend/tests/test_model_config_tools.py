"""model-config 批次 2：名册里的能力挂成 agent 工具。

计划「内置工具与分发工具定义落 ``model_config/``，经 ``registry_overlay.py`` 的 harness 钩子挂载，``tools.py`` 只做挂载点」。
对应验证清单「``MODEL_REGISTRY_SOURCE=yaml`` 时：名册 = yaml、搜索 / 抓取回到 DDG + Jina、ASR / OCR 工具不挂载」在工具
装配这一层的断言：

- 名册取自库：搜索 / 抓取由名册里的绑定接管（``tools:`` 段里同名的不再加载），有启用的识别绑定才挂 ``transcribe_audio`` /
  ``ocr_document``；
- yaml 模式 / 回滚 / 名册 degraded / 时钟没起：一个都不挂，``tools:`` 段照旧；
- 名册里没有搜索绑定时，``tools:`` 段的搜索工具照旧加载——只让位给名册真正挂上来的工具。

adapter 用桩：这里验的是挂载与工具的输入输出，请求构造与响应解析在 ``test_model_config_adapters_360.py``。
测试里的密钥值都是现场生成的占位串；上游一个请求都不发。
"""

from __future__ import annotations

import json
import secrets as pysecrets
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
import sqlalchemy as sa
from fastapi import FastAPI

from app.gateway.model_config import adapters, dispatch
from app.gateway.model_config import registry_clock as clock
from app.gateway.model_config import tools as mc_tools
from app.gateway.model_config.adapters.base import Adapter, AdapterError, DocumentInput, EmptyResult, FetchResult, OcrResult, SearchItem, SearchResult, Transcript, Utterance
from app.gateway.model_config.adapters.legacy import DuckDuckGoSearchAdapter, JinaFetchAdapter
from app.gateway.model_config.materialize import DispatchTarget
from app.gateway.model_config.schemas import CAPABILITY_OCR, JSON_ASR, JSON_SEARCH
from app.gateway.model_config.store import ModelConfigStore
from deerflow.config import registry_overlay as ro
from deerflow.config.app_config import AppConfig, reset_app_config, set_app_config
from deerflow.config.sandbox_config import SandboxConfig
from deerflow.config.tool_config import ToolConfig
from deerflow.persistence.engine import close_engine, get_session_factory, init_engine
from deerflow.persistence.external_api_calls.model import ExternalApiCallRow
from deerflow.tools.tools import get_available_tools

DDG_SEARCH_TOOL = "deerflow.community.ddg_search.tools:web_search_tool"
JINA_FETCH_TOOL = "deerflow.community.jina_ai.tools:web_fetch_tool"

RAW: dict[str, Any] = {
    "sandbox": {"use": "local"},
    "models": [{"name": "m-a", "use": "deerflow.models.patched_openai:PatchedChatOpenAI", "model": "up-a", "api_key": "$MC_TEST_360_KEY"}],
    # yaml 时代的搜索 / 抓取：seed 会把它们登记成无密钥 / 既有的渠道与绑定
    "tools": [
        {"name": "web_search", "group": "web", "use": DDG_SEARCH_TOOL, "max_results": 5},
        {"name": "web_fetch", "group": "web", "use": JINA_FETCH_TOOL, "timeout": 10},
    ],
}


class _Stub(Adapter):
    """按方法记下调用，按 ``replies`` 回结果；``replies`` 里是异常就抛。"""

    credential_required = False
    calls: list[tuple[Any, ...]] = []

    async def search(self, query: str, *, max_results: int = 5) -> SearchResult:
        _Stub.calls.append(("search", self.target.name, query, max_results))
        return _reply("search", SearchResult(query=query, items=(SearchItem(title="Example Domain", url="https://example.com", content="This domain is for use in examples."),)))

    async def fetch(self, url: str) -> FetchResult:
        _Stub.calls.append(("fetch", self.target.name, url))
        return _reply("fetch", FetchResult(text="# Example Domain\n\nThis domain is for use in examples."))

    async def transcribe(self, audio) -> Transcript:
        _Stub.calls.append(("transcribe", self.target.name, audio.suffix, audio.data))
        return _reply("transcribe", Transcript(text="有宝贝打出了鼓励", utterances=(Utterance(text="有宝贝打出了鼓励", start_ms=530, end_ms=3610),), duration_ms=4000))

    async def recognize(self, document: DocumentInput) -> OcrResult:
        _Stub.calls.append(("recognize", self.target.name, document.suffix, document.data))
        return _reply("recognize", OcrResult(text="第一页的识别结果"))


REPLIES: dict[str, Any] = {}


def _reply(kind: str, default: Any) -> Any:
    reply = REPLIES.get(kind, default)
    if isinstance(reply, BaseException):
        raise reply
    return reply


@pytest_asyncio.fixture()
async def db(tmp_path):
    await init_engine("sqlite", url=f"sqlite+aiosqlite:///{tmp_path / 'tools.db'}", sqlite_dir=str(tmp_path))
    try:
        yield get_session_factory()
    finally:
        await close_engine()


@pytest.fixture(autouse=True)
def key_env(monkeypatch: pytest.MonkeyPatch) -> str:
    value = "sk-360-" + pysecrets.token_hex(8)
    monkeypatch.setenv("MC_TEST_360_KEY", value)
    return value


@pytest.fixture(autouse=True)
def clean_state():
    clock.reset_registry_state()
    ro.clear_tool_provider()
    _Stub.calls.clear()
    REPLIES.clear()
    yield
    clock.reset_registry_state()
    ro.clear_tool_provider()
    reset_app_config()
    _Stub.calls.clear()
    REPLIES.clear()


@pytest.fixture()
def store(db) -> ModelConfigStore:
    return ModelConfigStore(db, actor="admin-1")


@pytest_asyncio.fixture()
async def seeded(store: ModelConfigStore) -> AppConfig:
    """先过一遍 seed：DuckDuckGo 搜索与 Jina 抓取各成一条置顶的绑定。"""
    config = AppConfig.model_validate(AppConfig.resolve_env_variables(RAW))
    await store.seed_if_needed(config=config, raw_yaml=RAW)
    return config


@pytest_asyncio.fixture()
async def clock_app():
    app = FastAPI()
    try:
        yield app
    finally:
        await clock.stop_registry_clock(app)
        clock.reset_registry_state()


@pytest.fixture()
def stub_legacy_adapters(monkeypatch: pytest.MonkeyPatch) -> None:
    """既有实现换成桩：不发包，也看得出调用落在哪条绑定上。"""
    monkeypatch.setitem(adapters.ADAPTERS, ("ddg_search", "ddg"), _Stub)
    monkeypatch.setitem(adapters.ADAPTERS, ("reader_fetch", "jina"), _Stub)
    monkeypatch.setitem(adapters.ADAPTERS, (JSON_ASR, "qihu"), _Stub)


@pytest.fixture()
def no_mcp(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("deerflow.config.extensions_config.ExtensionsConfig.from_file", lambda: SimpleNamespace(get_enabled_mcp_servers=lambda: []))
    monkeypatch.setattr("deerflow.mcp.cache.get_cached_mcp_tools", lambda: [])


async def _asr_channel(store: ModelConfigStore, name: str = "360 语音识别") -> dict:
    channel = await store.create_channel(name=name, protocol_family=JSON_ASR, preset="qihu", base_url="https://api.360.cn/v1")
    await store.add_credential(channel["id"], source="env", env_var="MC_TEST_360_KEY")
    return channel


def _by_name(tools: list) -> dict[str, Any]:
    return {tool.name: tool for tool in tools}


def _load(config: AppConfig, groups: list[str] | None = None) -> dict[str, Any]:
    return _by_name(get_available_tools(groups=groups, include_mcp=False, app_config=config))


async def _rows(model) -> list:
    async with get_session_factory()() as session:
        return list((await session.execute(sa.select(model))).scalars().all())


def _origin(tool: Any) -> str:
    """工具对象背后的函数所在模块：同步函数在 ``func``、异步在 ``coroutine``。"""
    return (tool.func or tool.coroutine).__module__


def _runtime(thread_data: dict) -> SimpleNamespace:
    return SimpleNamespace(state={"sandbox": {"sandbox_id": "local"}, "thread_data": thread_data}, context={"thread_id": "thread-1"})


@pytest.fixture()
def thread_files(tmp_path: Path) -> dict:
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    (uploads / "meeting.wav").write_bytes(b"RIFFfake-audio")
    (uploads / "scan.pdf").write_bytes(b"%PDF-1.4 fake")
    (uploads / "notes.txt").write_text("不是音频也不是文档")
    return {"workspace_path": str(tmp_path / "workspace"), "uploads_path": str(uploads), "outputs_path": str(tmp_path / "outputs")}


# ---------------------------------------------------------------------------
# 挂载：名册取自库 vs yaml / degraded
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_in_yaml_mode_search_and_fetch_come_straight_from_the_tools_section_and_nothing_is_mounted(
    store: ModelConfigStore, seeded: AppConfig, stub_legacy_adapters: None, clock_app: FastAPI, monkeypatch: pytest.MonkeyPatch, no_mcp: None
) -> None:
    """回滚开关是整个名册的开关：库里配了搜索 / 识别也不接管，搜索 / 抓取回到 DDG + Jina，识别工具不挂。"""
    monkeypatch.setenv("MODEL_REGISTRY_SOURCE", "yaml")
    asr = await _asr_channel(store)
    await store.create_binding(channel_id=asr["id"], capability="asr", name="360 识别", upstream_model="volcengine/asr-turbo")
    set_app_config(seeded)
    await clock.start_registry_clock(clock_app, seeded)

    mounted = _load(seeded, ["web"])

    assert clock.registry_source() == "yaml"
    assert (_origin(mounted["web_search"]), _origin(mounted["web_fetch"])) == ("deerflow.community.ddg_search.tools", "deerflow.community.jina_ai.tools"), "tools 段里的那两个工具对象原样加载"
    assert "transcribe_audio" not in mounted and "ocr_document" not in mounted
    assert "web_search_unavailable" not in mounted


@pytest.mark.asyncio
async def test_a_degraded_registry_mounts_nothing_and_the_tools_section_still_works(store: ModelConfigStore, seeded: AppConfig, stub_legacy_adapters: None, clock_app: FastAPI, no_mcp: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """首发构建失败：名册 degraded，运行时服务 yaml 基线，工具也照旧——不能出现「搜索工具没了」的半接管。"""

    async def _broken(session_factory, config):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(clock, "_build", _broken)
    set_app_config(seeded)
    await clock.start_registry_clock(clock_app, seeded)

    mounted = _load(seeded, ["web"])

    assert clock.registry_source() == "yaml-degraded"
    assert _origin(mounted["web_search"]) == "deerflow.community.ddg_search.tools"
    assert "transcribe_audio" not in mounted


@pytest.mark.asyncio
async def test_in_db_mode_the_registry_takes_over_search_and_fetch_and_mounts_transcription(store: ModelConfigStore, seeded: AppConfig, stub_legacy_adapters: None, clock_app: FastAPI, no_mcp: None, caplog: pytest.LogCaptureFixture) -> None:
    asr = await _asr_channel(store)
    await store.create_binding(channel_id=asr["id"], capability="asr", name="360 识别", upstream_model="volcengine/asr-turbo")
    set_app_config(seeded)
    await clock.start_registry_clock(clock_app, seeded)

    mounted = _load(seeded, ["web"])

    assert clock.registry_source() == "db"
    assert mounted["web_search"] is mc_tools.web_search, "名册的分发工具顶掉了 tools 段里的同名工具"
    assert mounted["web_fetch"] is mc_tools.web_fetch
    assert "transcribe_audio" in mounted, "有启用的语音识别绑定才挂"
    assert "ocr_document" not in mounted, "没有启用的文档识别绑定就不挂"
    assert "web_search_unavailable" not in mounted, "名册供上了 web 组工具，不再触发「搜索不可用」兜底"
    assert (mounted["web_search"].metadata or {}).get("group") == "web", "挂载的工具要能被认出来属于 web 组"
    assert not [record for record in caplog.records if "Duplicate tool name" in record.getMessage()], "同名工具在加载前就让位，不靠事后去重——那会留一条让人去查 config.yaml 的告警"


@pytest.mark.asyncio
async def test_a_same_name_mcp_or_builtin_tool_yields_to_the_registry_without_a_duplicate_warning(
    store: ModelConfigStore, seeded: AppConfig, stub_legacy_adapters: None, clock_app: FastAPI, no_mcp: None, monkeypatch: pytest.MonkeyPatch, caplog
) -> None:
    """名册接管是有意的：内置 / MCP / ACP 里的同名工具让位，不刷「重复注册、去查 config.yaml」的告警。"""
    from langchain_core.tools import tool as make_tool

    @make_tool("web_search")
    def mcp_web_search(query: str) -> str:
        """MCP 上的同名搜索。"""
        return "mcp"

    monkeypatch.setattr("deerflow.config.extensions_config.ExtensionsConfig.from_file", lambda: SimpleNamespace(get_enabled_mcp_servers=lambda: ["search-mcp"]))
    monkeypatch.setattr("deerflow.mcp.cache.get_cached_mcp_tools", lambda: [mcp_web_search])
    set_app_config(seeded)
    await clock.start_registry_clock(clock_app, seeded)

    mounted = _by_name(get_available_tools(groups=["web"], include_mcp=True, app_config=seeded))

    assert mounted["web_search"] is mc_tools.web_search, "名册的工具排在最前，同名的 MCP 工具按名字让位"
    assert not [record for record in caplog.records if "Duplicate tool name" in record.getMessage()], "有意接管不是重复注册"


@pytest.mark.asyncio
async def test_disabling_a_binding_unmounts_its_tool_on_the_next_refresh(store: ModelConfigStore, seeded: AppConfig, stub_legacy_adapters: None, clock_app: FastAPI, no_mcp: None) -> None:
    """挂不挂跟着绑定走：停用搜索绑定后，搜索回到 tools 段的 DuckDuckGo；停用识别绑定后，识别工具摘掉。都是热生效。"""
    asr = await _asr_channel(store)
    recognition = await store.create_binding(channel_id=asr["id"], capability="asr", name="360 识别", upstream_model="volcengine/asr-turbo")
    set_app_config(seeded)
    await clock.start_registry_clock(clock_app, seeded)
    assert _load(seeded, ["web"])["web_search"] is mc_tools.web_search

    ddg = next(binding for binding in await store.list_bindings("search") if binding["protocol_family"] == "ddg_search")
    await store.update_binding(ddg["id"], version=ddg["version"], patch={"enabled": False})
    await store.update_binding(recognition["id"], version=recognition["version"], patch={"enabled": False})
    assert await clock.refresh_if_stale(seeded) is True

    mounted = _load(seeded, ["web"])
    assert _origin(mounted["web_search"]) == "deerflow.community.ddg_search.tools", "名册里没有搜索绑定了，tools 段的搜索工具照旧加载"
    assert mounted["web_fetch"] is mc_tools.web_fetch, "抓取的绑定还在：照旧由名册接管"
    assert "transcribe_audio" not in mounted


@pytest.mark.asyncio
async def test_a_config_tool_whose_name_the_registry_does_not_take_is_left_alone(store: ModelConfigStore, seeded: AppConfig, stub_legacy_adapters: None, clock_app: FastAPI, no_mcp: None) -> None:
    """让位只看名字：名册没挂同名工具的配置条目照常加载。"""
    from deerflow.tools import tools as harness_tools

    config = seeded.model_copy(update={"tools": [*seeded.tools, ToolConfig(name="image_search", group="web", use="fake:image_search")]})
    set_app_config(config)
    await clock.start_registry_clock(clock_app, config)
    loaded: list[str] = []
    real_resolve = harness_tools.resolve_variable

    def resolve(use: str, base: Any) -> Any:
        if use == "fake:image_search":
            loaded.append(use)
            return SimpleNamespace(name="image_search")
        return real_resolve(use, base)

    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr(harness_tools, "resolve_variable", resolve)
        mounted = _load(config, ["web"])

    assert "image_search" in mounted and loaded == ["fake:image_search"]
    assert mounted["web_search"] is mc_tools.web_search


@pytest.mark.asyncio
async def test_web_tools_follow_the_tool_groups_but_recognition_tools_are_builtin(store: ModelConfigStore, seeded: AppConfig, stub_legacy_adapters: None, clock_app: FastAPI, no_mcp: None) -> None:
    """子代理只要了别的工具组时不给搜索 / 抓取；识别工具与其它内置工具一样不随组过滤。"""
    asr = await _asr_channel(store)
    await store.create_binding(channel_id=asr["id"], capability="asr", name="360 识别", upstream_model="volcengine/asr-turbo")
    set_app_config(seeded)
    await clock.start_registry_clock(clock_app, seeded)

    mounted = _load(seeded, ["file:read"])

    assert "web_search" not in mounted and "web_fetch" not in mounted
    assert "transcribe_audio" in mounted
    assert _load(seeded, None)["web_search"] is mc_tools.web_search, "不带组（主代理）时搜索 / 抓取都在"


@pytest.mark.asyncio
async def test_stopping_the_registry_clock_unmounts_everything(store: ModelConfigStore, seeded: AppConfig, stub_legacy_adapters: None, clock_app: FastAPI, no_mcp: None, monkeypatch: pytest.MonkeyPatch) -> None:
    set_app_config(seeded)
    await clock.start_registry_clock(clock_app, seeded)
    assert ro.registry_tools(["web"])
    await clock.stop_registry_clock(clock_app)
    # 就算分发层还有目标（被测试注入），停机后挂载点也不再向名册要工具：注入物已经摘掉
    monkeypatch.setattr(dispatch, "capability_targets", lambda capability: (object(),))

    assert ro.registry_tools(["web"]) == []
    assert _load(seeded, ["web"])["web_search"].func.__module__ == "deerflow.community.ddg_search.tools"


def test_the_harness_mount_point_works_with_any_injected_provider(clean_state, no_mcp: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """挂载点本身不依赖 app 侧：注入什么就挂什么，同名的配置工具让位，web 组计数把它算进去。"""
    from deerflow.tools import tools as harness_tools

    fake_search = SimpleNamespace(name="web_search", metadata={"group": "web"})
    fake_fetch = SimpleNamespace(name="web_fetch", metadata={"group": "web"})
    loaded: list[str] = []
    monkeypatch.setattr(harness_tools, "resolve_variable", lambda use, base: (loaded.append(use), SimpleNamespace(name=use.split(":")[-1]))[1])
    config = AppConfig(sandbox=SandboxConfig(use="local"), models=[], tools=[ToolConfig(name="web_search", group="web", use="fake:web_search"), ToolConfig(name="image_search", group="web", use="fake:image_search")])
    ro.set_tool_provider(lambda groups: [fake_search, fake_fetch])

    try:
        tools = get_available_tools(groups=["web"], include_mcp=False, app_config=config)
    finally:
        ro.clear_tool_provider()

    assert _by_name(tools)["web_search"] is fake_search
    assert loaded == ["fake:image_search"], "同名的配置工具不再加载；别的照常"
    assert "web_search_unavailable" not in _by_name(tools), "注入的 web 组工具算进 C-06 的计数"


# ---------------------------------------------------------------------------
# 工具的输入输出
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_web_search_returns_the_same_shape_the_yaml_era_tool_returned(store: ModelConfigStore, seeded: AppConfig, stub_legacy_adapters: None, clock_app: FastAPI, no_mcp: None) -> None:
    set_app_config(seeded)
    await clock.start_registry_clock(clock_app, seeded)

    found = await mc_tools.web_search.ainvoke({"query": "量子计算 最新进展", "max_results": 3})
    REPLIES["search"] = SearchResult(query="量子计算 最新进展")
    empty = await mc_tools.web_search.ainvoke({"query": "量子计算 最新进展"})

    assert json.loads(found) == {"query": "量子计算 最新进展", "total_results": 1, "results": [{"title": "Example Domain", "url": "https://example.com", "content": "This domain is for use in examples."}]}
    assert found == json.dumps(json.loads(found), indent=2, ensure_ascii=False), "与 DuckDuckGo 工具同一个序列化形态"
    assert json.loads(empty) == {"error": "No results found", "query": "量子计算 最新进展"}, "没有结果时与 yaml 时代的工具同一句话"
    assert _Stub.calls[0] == ("search", "DuckDuckGo 搜索", "量子计算 最新进展", 3), "调用落在 seed 出来的那条 DuckDuckGo 绑定上"


@pytest.mark.asyncio
async def test_web_search_failures_are_reported_not_swallowed(store: ModelConfigStore, seeded: AppConfig, stub_legacy_adapters: None, clock_app: FastAPI, no_mcp: None) -> None:
    """既有工具把网络失败与「没有结果」混成同一句话；分发工具把原因说出来。seed 只带来一条搜索绑定，所以可重试的失败
    到最后是「试过的绑定都没调通」。"""
    set_app_config(seeded)
    await clock.start_registry_clock(clock_app, seeded)
    REPLIES["search"] = AdapterError("DuckDuckGo 限流", status_code=429, retryable=True)

    exhausted = await mc_tools.web_search.ainvoke({"query": "x"})
    REPLIES["search"] = AdapterError("搜索接口返回错误：未开通这个档位")
    final = await mc_tools.web_search.ainvoke({"query": "x"})

    assert "搜索服务不可用" in exhausted and "DuckDuckGo 限流" in exhausted
    assert final.startswith("搜索失败：") and "未开通这个档位" in final, "换一条绑定也不会好的错误，把原因交给模型"


@pytest.mark.asyncio
async def test_when_every_search_binding_came_back_empty_it_is_no_results_not_an_outage(store: ModelConfigStore, seeded: AppConfig, stub_legacy_adapters: None, clock_app: FastAPI, no_mcp: None) -> None:
    """既有 DuckDuckGo 工具的「No results found」既有真没有结果、也有网络失败：adapter 抛 EmptyResult 交给下一条绑定；
    试过的都空时模型拿到的仍是 yaml 时代那句话——不是「服务不可用」。"""
    set_app_config(seeded)
    await clock.start_registry_clock(clock_app, seeded)
    REPLIES["search"] = EmptyResult("没有找到任何结果。")

    out = await mc_tools.web_search.ainvoke({"query": "量子计算"})

    assert json.loads(out) == {"error": "No results found", "query": "量子计算"}


@pytest.mark.asyncio
async def test_an_empty_first_binding_moves_on_and_a_real_failure_on_the_next_one_is_still_reported(
    store: ModelConfigStore, seeded: AppConfig, stub_legacy_adapters: None, clock_app: FastAPI, no_mcp: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """空结果之后换下一条绑定；下一条真失败了就把原因交给模型——不因为前一条是空的就改口说「没有结果」。"""
    channel = await store.create_channel(name="360 智搜", protocol_family=JSON_SEARCH, preset="qihu", base_url="https://api.360.cn/v1")
    await store.add_credential(channel["id"], source="env", env_var="MC_TEST_360_KEY")
    await store.create_binding(channel_id=channel["id"], capability="search", name="360 智搜", upstream_model="aiso-pro")

    class _Broken(_Stub):
        async def search(self, query: str, *, max_results: int = 5) -> SearchResult:
            _Stub.calls.append(("search", self.target.name, query, max_results))
            raise AdapterError("搜索接口返回错误：未开通这个档位")

    monkeypatch.setitem(adapters.ADAPTERS, (JSON_SEARCH, "qihu"), _Broken)
    set_app_config(seeded)
    await clock.start_registry_clock(clock_app, seeded)
    REPLIES["search"] = EmptyResult("没有找到任何结果。")

    out = await mc_tools.web_search.ainvoke({"query": "量子计算"})

    assert out.startswith("搜索失败：") and "未开通这个档位" in out
    assert [call[1] for call in _Stub.calls] == ["DuckDuckGo 搜索", "360 智搜"], "空结果之后换下一条绑定"


@pytest.mark.asyncio
async def test_web_fetch_returns_the_page_text_and_an_error_line_like_the_reader_tools(store: ModelConfigStore, seeded: AppConfig, stub_legacy_adapters: None, clock_app: FastAPI, no_mcp: None) -> None:
    set_app_config(seeded)
    await clock.start_registry_clock(clock_app, seeded)

    page = await mc_tools.web_fetch.ainvoke({"url": "https://example.com"})
    REPLIES["fetch"] = AdapterError("抓取失败：jina reader timed out", status_code=502, retryable=True)
    failed = await mc_tools.web_fetch.ainvoke({"url": "https://example.com"})

    assert page == "# Example Domain\n\nThis domain is for use in examples."
    assert _Stub.calls[0] == ("fetch", "Jina 抓取", "https://example.com")
    assert failed.startswith("Error: ") and "jina reader timed out" in failed, "与 Reader 工具同一个「Error: …」约定"


@pytest.mark.asyncio
async def test_when_every_fetch_binding_came_back_empty_it_is_an_empty_page_not_an_outage(store: ModelConfigStore, seeded: AppConfig, stub_legacy_adapters: None, clock_app: FastAPI, no_mcp: None) -> None:
    """360 网页分析没读到正文（页面要动态加载）是 EmptyResult：试过的都空时是「这个页面没有正文」，不是「抓取服务不可用」。"""
    set_app_config(seeded)
    await clock.start_registry_clock(clock_app, seeded)
    REPLIES["fetch"] = EmptyResult("网页分析没有读到正文（页面可能需要动态加载，或本身没有正文）。")

    out = await mc_tools.web_fetch.ainvoke({"url": "https://example.com"})

    assert out == "Error: 网页分析没有读到正文（页面可能需要动态加载，或本身没有正文）。"


@pytest.mark.asyncio
async def test_transcribe_audio_reads_a_workspace_file_and_meters_the_call(store: ModelConfigStore, seeded: AppConfig, stub_legacy_adapters: None, clock_app: FastAPI, no_mcp: None, thread_files: dict) -> None:
    asr = await _asr_channel(store)
    await store.create_binding(channel_id=asr["id"], capability="asr", name="360 识别", upstream_model="volcengine/asr-turbo")
    set_app_config(seeded)
    await clock.start_registry_clock(clock_app, seeded)

    transcript = await mc_tools.transcribe_audio.coroutine(runtime=_runtime(thread_files), audio_path="/mnt/user-data/uploads/meeting.wav")

    assert transcript == "[00:00:00.530 → 00:00:03.610] 有宝贝打出了鼓励"
    assert _Stub.calls[0] == ("transcribe", "360 识别", ".wav", b"RIFFfake-audio"), "本地字节与后缀一起交给 adapter"
    rows = [row for row in await _rows(ExternalApiCallRow) if row.method == "transcribe"]
    assert [(row.provider, row.status, row.metadata_json["model"]) for row in rows] == [("qihu_asr", "success", "volcengine/asr-turbo")], "识别调用进成本账本"


@pytest.mark.asyncio
async def test_transcribe_audio_refuses_files_it_should_not_read(store: ModelConfigStore, seeded: AppConfig, stub_legacy_adapters: None, clock_app: FastAPI, no_mcp: None, thread_files: dict, tmp_path: Path) -> None:
    """只读工作区 / 上传 / 产物目录下的音频与视频：宿主上的绝对路径、越界路径、别的格式、不存在的文件、拿不到线程目录，一律拒绝。"""
    asr = await _asr_channel(store)
    await store.create_binding(channel_id=asr["id"], capability="asr", name="360 识别", upstream_model="volcengine/asr-turbo")
    set_app_config(seeded)
    await clock.start_registry_clock(clock_app, seeded)
    outside = tmp_path / "secret.wav"
    outside.write_bytes(b"RIFFsecret")

    for path in (str(outside), "/mnt/user-data/uploads/../../../etc/passwd", "/mnt/user-data/uploads/notes.txt", "/mnt/user-data/uploads/missing.wav"):
        result = await mc_tools.transcribe_audio.coroutine(runtime=_runtime(thread_files), audio_path=path)
        assert result.startswith("Error: "), path
    without_thread = await mc_tools.transcribe_audio.coroutine(runtime=_runtime({}), audio_path="/mnt/user-data/uploads/meeting.wav")

    assert without_thread.startswith("Error: ")
    assert _Stub.calls == [], "一个字节都没送去识别"
    assert outside.read_bytes() == b"RIFFsecret"


@pytest.mark.asyncio
async def test_recognition_tools_refuse_outside_paths_and_oversized_files_before_reading(
    store: ModelConfigStore, seeded: AppConfig, stub_legacy_adapters: None, clock_app: FastAPI, no_mcp: None, thread_files: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """两道前置守卫各自可辨：目录外的路径在碰线程目录之前就被拒（文案是目录清单，不是沙箱校验的那句）；超过大小上限的文件不读、不送识别。"""
    asr = await _asr_channel(store)
    await store.create_binding(channel_id=asr["id"], capability="asr", name="360 识别", upstream_model="volcengine/asr-turbo")
    set_app_config(seeded)
    await clock.start_registry_clock(clock_app, seeded)
    outside = ("/etc/passwd", "/mnt/sandbox/other-thread/uploads/meeting.wav", "/mnt/user-data")

    for path in outside:
        for tool, argument in ((mc_tools.transcribe_audio, "audio_path"), (mc_tools.ocr_document, "file_path")):
            result = await tool.coroutine(runtime=_runtime(thread_files), **{argument: path})
            assert result == f"Error: Only files under {mc_tools._ALLOWED_ROOTS_TEXT} can be read", (tool.name, path)

    monkeypatch.setattr(mc_tools, "_MAX_AUDIO_BYTES", 12)
    monkeypatch.setattr(mc_tools, "_MAX_DOCUMENT_BYTES", 12)
    too_big = await mc_tools.transcribe_audio.coroutine(runtime=_runtime(thread_files), audio_path="/mnt/user-data/uploads/meeting.wav")
    too_big_doc = await mc_tools.ocr_document.coroutine(runtime=_runtime(thread_files), file_path="/mnt/user-data/uploads/scan.pdf")

    assert too_big == "Error: 音频 / 视频太大（0.0MB），无法处理。请压缩到 0MB 以内后重试。"
    assert too_big_doc == "Error: 文档太大（0.0MB），无法处理。请压缩到 0MB 以内后重试。"
    assert _Stub.calls == [], "一个字节都没送去识别"


@pytest.mark.asyncio
async def test_transcribe_audio_reports_upstream_failures(store: ModelConfigStore, seeded: AppConfig, stub_legacy_adapters: None, clock_app: FastAPI, no_mcp: None, thread_files: dict) -> None:
    asr = await _asr_channel(store)
    recognition = await store.create_binding(channel_id=asr["id"], capability="asr", name="360 识别", upstream_model="volcengine/asr-turbo")
    set_app_config(seeded)
    await clock.start_registry_clock(clock_app, seeded)
    REPLIES["transcribe"] = AdapterError("语音识别返回错误 21701：internal error")

    failed = await mc_tools.transcribe_audio.coroutine(runtime=_runtime(thread_files), audio_path="/mnt/user-data/uploads/meeting.wav")
    await store.update_binding(recognition["id"], version=recognition["version"], patch={"enabled": False})
    assert await clock.refresh_if_stale(seeded) is True
    unbound = await mc_tools.transcribe_audio.coroutine(runtime=_runtime(thread_files), audio_path="/mnt/user-data/uploads/meeting.wav")

    assert failed.startswith("识别失败：") and "21701" in failed
    assert "语音识别服务不可用" in unbound


@pytest.mark.asyncio
async def test_a_silent_recording_is_an_empty_transcript_not_a_broken_service(store: ModelConfigStore, seeded: AppConfig, stub_legacy_adapters: None, clock_app: FastAPI, no_mcp: None, thread_files: dict) -> None:
    """一段静音：上游调用成功且计费，只是没识别到东西。模型拿到的是「没有识别出任何内容」，不是「语音识别服务不可用」；
    账本那一行是成功（这次调用确实花钱了），标着 empty。"""
    asr = await _asr_channel(store)
    await store.create_binding(channel_id=asr["id"], capability="asr", name="360 识别", upstream_model="volcengine/asr-turbo")
    set_app_config(seeded)
    await clock.start_registry_clock(clock_app, seeded)
    REPLIES["transcribe"] = EmptyResult("没有识别出任何内容。", duration_ms=4000)

    out = await mc_tools.transcribe_audio.coroutine(runtime=_runtime(thread_files), audio_path="/mnt/user-data/uploads/meeting.wav")

    assert out == "没有识别出任何内容。"
    rows = [row for row in await _rows(ExternalApiCallRow) if row.method == "transcribe"]
    assert [(row.provider, row.status, row.metadata_json.get("empty"), row.metadata_json.get("error")) for row in rows] == [("qihu_asr", "success", True, None)]


def _ocr_target() -> DispatchTarget:
    return DispatchTarget(
        binding_id="b-ocr",
        name="DeepSeek 识别",
        capability=CAPABILITY_OCR,
        channel_id="c-ocr",
        channel_name="DeepSeek",
        protocol_family="multipart_ocr",
        preset="deepseek",
        base_url=None,
        upstream_model="deepseek-ocr",
        pricing_provider="deepseek_ocr",
    )


def _only_ocr(monkeypatch: pytest.MonkeyPatch) -> DispatchTarget:
    """文档识别的 adapter 随 DeepSeek 在批次 3 接入：这里直接给分发层一条识别目标，验工具这一段。"""
    target = _ocr_target()
    monkeypatch.setitem(adapters.ADAPTERS, ("multipart_ocr", "deepseek"), _Stub)
    monkeypatch.setattr(dispatch, "capability_targets", lambda capability: (target,) if capability == CAPABILITY_OCR else ())
    return target


@pytest.mark.asyncio
async def test_ocr_document_reads_the_document_and_returns_the_recognized_text(
    store: ModelConfigStore, seeded: AppConfig, stub_legacy_adapters: None, clock_app: FastAPI, no_mcp: None, thread_files: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    _only_ocr(monkeypatch)
    set_app_config(seeded)
    await clock.start_registry_clock(clock_app, seeded)

    text = await mc_tools.ocr_document.coroutine(runtime=_runtime(thread_files), file_path="/mnt/user-data/uploads/scan.pdf")
    rejected = await mc_tools.ocr_document.coroutine(runtime=_runtime(thread_files), file_path="/mnt/user-data/uploads/notes.txt")

    assert text == "第一页的识别结果"
    assert _Stub.calls[0] == ("recognize", "DeepSeek 识别", ".pdf", b"%PDF-1.4 fake")
    assert rejected.startswith("Error: ") and len(_Stub.calls) == 1


@pytest.mark.asyncio
async def test_a_document_without_any_text_is_not_reported_as_a_broken_service(
    store: ModelConfigStore, seeded: AppConfig, stub_legacy_adapters: None, clock_app: FastAPI, no_mcp: None, thread_files: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """一页空白 / 纯图片：上游调用成功，只是没识别到文字。模型拿到的是「没有识别出任何文字」，不是「文档识别服务不可用」。"""
    _only_ocr(monkeypatch)
    set_app_config(seeded)
    await clock.start_registry_clock(clock_app, seeded)
    REPLIES["recognize"] = EmptyResult("没有识别出任何文字。", pages=1)

    out = await mc_tools.ocr_document.coroutine(runtime=_runtime(thread_files), file_path="/mnt/user-data/uploads/scan.pdf")

    assert out == "没有识别出任何文字。"


@pytest.mark.asyncio
async def test_ocr_document_accepts_every_format_the_channel_reads(store: ModelConfigStore, seeded: AppConfig, stub_legacy_adapters: None, clock_app: FastAPI, no_mcp: None, thread_files: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """DeepSeek 文档识别收 PDF / Word / PPT / 图片：工具的后缀清单跟上，别在门口把 PPT 拦掉；不收的照旧在读文件之前拒。"""
    _only_ocr(monkeypatch)
    set_app_config(seeded)
    await clock.start_registry_clock(clock_app, seeded)
    uploads = Path(thread_files["uploads_path"])
    documents = ("slides.pptx", "report.docx", "notes.ppt", "letter.doc", "diagram.gif", "photo.JPG", "scan.webp", "frame.bmp", "archive.tiff")
    for name in documents:
        (uploads / name).write_bytes(b"fake-" + name.encode())

    for name in documents:
        assert await mc_tools.ocr_document.coroutine(runtime=_runtime(thread_files), file_path=f"/mnt/user-data/uploads/{name}") == "第一页的识别结果"

    rejected = await mc_tools.ocr_document.coroutine(runtime=_runtime(thread_files), file_path="/mnt/user-data/uploads/notes.txt")

    assert [(call[2], call[3]) for call in _Stub.calls] == [(Path(name).suffix.lower(), b"fake-" + name.encode()) for name in documents], "后缀原样（小写）连同字节交给 adapter，由它决定文件名与 MIME"
    assert rejected == f"Error: Unsupported file format: .txt. Supported formats: {', '.join(mc_tools._DOCUMENT_SUFFIXES)}"


# ---------------------------------------------------------------------------
# 登记：工具的名字与说明沿用 yaml 时代的那两个，提示词里的工具说明不变
# ---------------------------------------------------------------------------


def test_the_dispatch_tools_keep_the_yaml_era_names_and_descriptions() -> None:
    from deerflow.community import ddg_search, jina_ai

    assert mc_tools.web_search.name == ddg_search.tools.web_search_tool.name == "web_search"
    assert mc_tools.web_search.description == ddg_search.tools.web_search_tool.description
    assert mc_tools.web_fetch.name == jina_ai.tools.web_fetch_tool.name == "web_fetch"
    assert mc_tools.web_fetch.description == jina_ai.tools.web_fetch_tool.description
    assert {name: set(tool.args) for name, tool in (("web_search", mc_tools.web_search), ("web_fetch", mc_tools.web_fetch))} == {"web_search": {"query", "max_results"}, "web_fetch": {"url"}}
    assert set(mc_tools.transcribe_audio.args) == {"audio_path"}, "runtime 是注入参数，不进模型看到的参数表"
    assert set(mc_tools.ocr_document.args) == {"file_path"}


def test_the_recognition_tools_are_only_builtins_and_never_part_of_the_web_group() -> None:
    assert (mc_tools.transcribe_audio.metadata or {}).get("group") is None
    assert (mc_tools.ocr_document.metadata or {}).get("group") is None


def test_legacy_adapters_are_the_seeded_keyless_implementations() -> None:
    """既有实现仍由 seed 出来的那两条绑定兜底：它们的 adapter 没有被分发工具绕开。"""
    assert adapters.lookup("ddg_search", "ddg") is DuckDuckGoSearchAdapter
    assert adapters.lookup("reader_fetch", "jina") is JinaFetchAdapter
