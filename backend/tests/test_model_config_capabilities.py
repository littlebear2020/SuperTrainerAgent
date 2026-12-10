"""model-config 批次 2：快照里的能力分发段。

对应计划验证清单里「音色 / 媒体类型 / 计价归因」上游的那一段——``materialize.capabilities``：
启用的 TTS / ASR / OCR / 搜索 / 抓取绑定 → 按优先级排好的分发目标（含解密后的凭据），以及读侧入口
``registry_clock.capability_targets()``。「``MODEL_REGISTRY_SOURCE=yaml`` 时不暴露分发目标」是行为级条目
「搜索 / 抓取回到 DDG+Jina、ASR/OCR 工具不挂载」的前一半（后一半在 ``test_model_config_tools.py``）。

adapter 登记与否只决定一条绑定「生不生效」：这里用桩，真实 adapter 的请求构造与响应解析在
``test_model_config_adapters_360.py``。

测试里的密钥值都是现场生成的占位串。
"""

from __future__ import annotations

import secrets as pysecrets

import pytest
import pytest_asyncio
from fastapi import FastAPI

from app.gateway.model_config import adapters
from app.gateway.model_config import registry_clock as clock
from app.gateway.model_config.errors import InvalidInput
from app.gateway.model_config.materialize import DispatchTarget, build_registry_snapshot, channel_voice_id, voice_namespace
from app.gateway.model_config.schemas import (
    COMBOS,
    PRESETS,
    ASRVolcengineParams,
    BrowserFetchParams,
    FreeParams,
    OcrDeepSeekParams,
    Search360Params,
    SearchDeepSeekParams,
    SearchVolcengineParams,
    TTSDeepSeekVoiceParams,
    TTSVoiceParams,
    default_pricing_provider,
    find_combo,
    validate_channel_shape,
    validate_params,
)
from app.gateway.model_config.store import ModelConfigStore
from deerflow.config.app_config import AppConfig, reset_app_config, set_app_config
from deerflow.persistence.engine import close_engine, get_session_factory, init_engine
from deerflow.persistence.media_pricing.model import MediaPricingRow

TOOL_FAMILIES = ("sse_tts", "json_asr", "json_search", "chat_browser")


@pytest_asyncio.fixture()
async def db(tmp_path):
    await init_engine("sqlite", url=f"sqlite+aiosqlite:///{tmp_path / 'capabilities.db'}", sqlite_dir=str(tmp_path))
    try:
        yield get_session_factory()
    finally:
        await close_engine()


@pytest.fixture(autouse=True)
def key_env(monkeypatch: pytest.MonkeyPatch) -> str:
    value = "sk-360-" + pysecrets.token_hex(8)
    monkeypatch.setenv("MC_TEST_360_KEY", value)
    monkeypatch.delenv("MC_TEST_UNSET_KEY", raising=False)
    return value


@pytest.fixture(autouse=True)
def clean_clock():
    clock.reset_registry_state()
    yield
    clock.reset_registry_state()
    reset_app_config()


@pytest.fixture()
def store(db) -> ModelConfigStore:
    return ModelConfigStore(db, actor="admin-1")


@pytest.fixture()
def stub_adapters(monkeypatch: pytest.MonkeyPatch) -> None:
    """物化只问「这个协议族 × 预设登记了 adapter 没有」，不关心它怎么调上游：这里登记基类当桩。"""
    for family in TOOL_FAMILIES:
        monkeypatch.setitem(adapters.ADAPTERS, (family, "qihu"), adapters.Adapter)


@pytest_asyncio.fixture()
async def seeded(store: ModelConfigStore) -> AppConfig:
    """先过一遍 seed：分发段搭在已导入的名册上（没 seed 时整份快照都构建不出来）。"""
    raw = {"models": [{"name": "m-a", "use": "deerflow.models.patched_openai:PatchedChatOpenAI", "model": "up-a", "api_key": "$MC_TEST_360_KEY"}]}
    config = AppConfig.model_validate(AppConfig.resolve_env_variables({"sandbox": {"use": "local"}, **raw}))
    await store.seed_if_needed(config=config, raw_yaml=raw)
    return config


async def _tool_channel(store: ModelConfigStore, name: str, family: str, *, env_var: str | None = "MC_TEST_360_KEY", preset: str | None = "qihu") -> dict:
    channel = await store.create_channel(name=name, protocol_family=family, preset=preset, base_url="https://api.360.cn/v1")
    if env_var:
        await store.add_credential(channel["id"], source="env", env_var=env_var)
    return channel


# ---------------------------------------------------------------------------
# 可建的组合：登记了 adapter 的才放行
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("capability", "family", "params_model", "provider"),
    [
        ("tts", "sse_tts", TTSVoiceParams, "qihu_tts"),
        ("asr", "json_asr", None, "qihu_asr"),
        ("search", "json_search", Search360Params, "qihu_search"),
        ("fetch", "chat_browser", BrowserFetchParams, "qihu_fetch"),
    ],
)
def test_360_tool_combos_are_buildable(capability: str, family: str, params_model, provider: str) -> None:
    combo = find_combo(capability, family, "qihu")
    assert combo is not None, "批次 2 登记的四个 360 组合要能建绑定"
    assert combo.pricing_provider == provider, "成本账本里的 provider 键跟着组合走"
    if params_model is not None:
        assert combo.params_model is params_model


def test_360_ocr_and_other_presets_are_not_implied() -> None:
    assert find_combo("ocr", "json_asr", "qihu") is None, "360 文档识别本期不接"
    # 组合是按「协议族 × 预设」登记的：别的预设不跟着 360 一起被放开
    assert find_combo("tts", "sse_tts", None) is None
    assert find_combo("search", "json_search", None) is None
    assert find_combo("asr", "json_asr", None) is None
    assert find_combo("fetch", "chat_browser", None) is None
    assert set(PRESETS["qihu"].families) >= set(TOOL_FAMILIES), "渠道表单里选得到这几个协议族"


def test_search_params_stay_inside_the_documented_range() -> None:
    assert validate_params("search", "json_search", "qihu", {"count": 20, "fresh_day": 7, "summary_len": 300}) == {"count": 20, "fresh_day": 7, "summary_len": 300}
    assert validate_params("search", "json_search", "qihu", None) == {}, "不填就都是默认值，不往库里写"
    for bad in ({"count": 21}, {"count": 0}, {"summary_len": 10}, {"summary_len": 3001}, {"fresh_day": -1}):
        with pytest.raises(InvalidInput):
            validate_params("search", "json_search", "qihu", bad)


def test_a_tts_binding_can_pin_its_own_synthesis_model() -> None:
    assert validate_params("tts", "sse_tts", "qihu", {"gender": "female", "model": "qihoo/tts-x"}) == {"gender": "female", "model": "qihoo/tts-x"}


def test_pricing_provider_follows_the_combo() -> None:
    assert default_pricing_provider("search", {}, protocol_family="json_search", preset="qihu") == "qihu_search"
    assert default_pricing_provider("asr", {}, protocol_family="json_asr", preset="qihu") == "qihu_asr"
    assert default_pricing_provider("fetch", {}, protocol_family="chat_browser", preset="qihu") == "qihu_fetch"
    assert default_pricing_provider("tts", {}, protocol_family="sse_tts", preset="qihu") == "qihu_tts"
    assert default_pricing_provider("tts", {}, protocol_family="openspeech_tts", preset="volcengine") == "doubao_tts"
    assert default_pricing_provider("search", {}, protocol_family="ddg_search", preset="ddg") is None, "DuckDuckGo 不计量"
    # 批次 1a 的口径不变
    assert default_pricing_provider("tts", {}) == "doubao_tts"
    assert default_pricing_provider("video", {"provider": "seedance-fast"}) == "seedance"
    assert default_pricing_provider("llm", {}) is None


@pytest.mark.asyncio
async def test_a_paid_combo_is_unpriced_until_the_admin_adds_a_price(store: ModelConfigStore, key_env: str) -> None:
    channel = await _tool_channel(store, "360 搜索", "json_search")
    binding = await store.create_binding(channel_id=channel["id"], capability="search", name="360 智搜", upstream_model="aiso-pro")
    assert binding["unpriced"] is True, "360 搜索是计费接口：没建价就是未定价"

    async with get_session_factory()() as session:
        session.add(MediaPricingRow(provider="qihu_search", model_id="aiso-pro", media_type="search", unit="per_request", unit_price=0.02))
        await session.commit()

    assert (await store.get_binding(binding["id"]))["unpriced"] is False, "档位就是上游模型：可以按档位建模型级的价"


@pytest.mark.asyncio
async def test_duckduckgo_is_free_not_unpriced(store: ModelConfigStore) -> None:
    channel = await store.create_channel(name="DuckDuckGo", protocol_family="ddg_search", preset="ddg", auth_style="none")
    binding = await store.create_binding(channel_id=channel["id"], capability="search", name="DuckDuckGo 搜索", upstream_model="DuckDuckGo")
    assert binding["unpriced"] is False, "无密钥的免费实现不该被标成「未定价」"


# ---------------------------------------------------------------------------
# 物化：绑定 → 分发目标
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_enabled_tool_bindings_become_ordered_dispatch_targets(store: ModelConfigStore, seeded: AppConfig, key_env: str, stub_adapters: None) -> None:
    search = await _tool_channel(store, "360 搜索", "json_search")
    pro = await store.create_binding(channel_id=search["id"], capability="search", name="360 智搜进阶版", upstream_model="aiso-pro", params={"count": 8}, priority=2)
    news = await store.create_binding(channel_id=search["id"], capability="search", name="360 新闻智搜", upstream_model="aiso-news", priority=1, visible_to_users=True)

    snapshot = await build_registry_snapshot(get_session_factory(), seeded)

    targets = snapshot.capabilities["search"]
    assert [(t.binding_id, t.upstream_model) for t in targets] == [(news["id"], "aiso-news"), (pro["id"], "aiso-pro")], "能力内按优先级升序"
    first = targets[1]
    assert (first.name, first.protocol_family, first.preset, first.base_url, first.api_key) == ("360 智搜进阶版", "json_search", "qihu", "https://api.360.cn/v1", key_env)
    assert (first.params, first.pricing_provider, first.visible_to_users) == ({"count": 8}, "qihu_search", False)
    assert set(snapshot.capabilities) == {"search"}, "没有启用的绑定就不出现这个能力；对话 / 生图 / 生视频不在分发段里"
    assert snapshot.warnings == ()


@pytest.mark.asyncio
async def test_a_disabled_binding_or_channel_or_unusable_credential_is_not_dispatched(store: ModelConfigStore, seeded: AppConfig, key_env: str, stub_adapters: None) -> None:
    live = await _tool_channel(store, "360 搜索", "json_search")
    dead = await _tool_channel(store, "360 搜索-渠道停用", "json_search")
    nokey = await _tool_channel(store, "360 搜索-没有凭据", "json_search", env_var=None)
    broken = await _tool_channel(store, "360 搜索-变量没设", "json_search", env_var="MC_TEST_UNSET_KEY")
    await store.create_binding(channel_id=live["id"], capability="search", name="在用", upstream_model="aiso-pro")
    await store.create_binding(channel_id=live["id"], capability="search", name="停用的绑定", upstream_model="aiso-max", enabled=False)
    await store.create_binding(channel_id=dead["id"], capability="search", name="渠道已停用", upstream_model="aiso-pro")
    await store.create_binding(channel_id=nokey["id"], capability="search", name="没有凭据", upstream_model="aiso-pro")
    await store.create_binding(channel_id=broken["id"], capability="search", name="变量没设", upstream_model="aiso-pro")
    await store.update_channel(dead["id"], version=dead["version"], patch={"enabled": False})

    snapshot = await build_registry_snapshot(get_session_factory(), seeded)

    assert [t.name for t in snapshot.capabilities["search"]] == ["在用"]
    assert not any("停用的绑定" in warning for warning in snapshot.warnings), "管理员自己停用的不是故障，不提醒"
    warned = " ".join(snapshot.warnings)
    assert "渠道已停用" in warned and "没有启用中的凭据" in warned and "MC_TEST_UNSET_KEY 未设置" in warned
    assert key_env not in warned, "提醒里不带密钥值"


@pytest.mark.asyncio
async def test_a_binding_whose_protocol_has_no_adapter_yet_is_not_dispatched(store: ModelConfigStore, seeded: AppConfig, key_env: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """「可建组合」与「adapter 已登记」是两回事：组合还在、adapter 被摘掉（或还没落地）时，绑定不生效并说明原因。"""
    search = await _tool_channel(store, "360 搜索", "json_search")
    await store.create_binding(channel_id=search["id"], capability="search", name="360 智搜", upstream_model="aiso-pro")
    monkeypatch.setattr(adapters, "lookup", lambda family, preset: None)

    snapshot = await build_registry_snapshot(get_session_factory(), seeded)

    assert snapshot.capabilities == {}
    assert any("360 智搜" in warning and "尚未接入" in warning for warning in snapshot.warnings)


@pytest.mark.asyncio
async def test_tts_bindings_become_namespaced_voices(store: ModelConfigStore, seeded: AppConfig, key_env: str, stub_adapters: None) -> None:
    tts = await _tool_channel(store, "360 语音合成", "sse_tts")
    vivi = await store.create_binding(channel_id=tts["id"], capability="tts", name="Vivi（360）", upstream_model="zh_female_vv_uranus_bigtts", params={"gender": "female"}, visible_to_users=True)
    hidden = await store.create_binding(channel_id=tts["id"], capability="tts", name="云舟（360，未上架）", upstream_model="zh_male_m191_uranus_bigtts", params={"gender": "male"})

    snapshot = await build_registry_snapshot(get_session_factory(), seeded)

    targets = snapshot.capabilities["tts"]
    assert [(t.binding_id, t.voice_id) for t in targets] == [(vivi["id"], "qihu:zh_female_vv_uranus_bigtts"), (hidden["id"], "qihu:zh_male_m191_uranus_bigtts")], "音色 id = 预设名:音色——与静态目录的 doubao: 前缀分开"
    assert [t.visible_to_users for t in targets] == [True, False], "没上架的也物化：上没上架只决定进不进用户选择器"
    assert (targets[0].params, targets[0].pricing_provider) == ({"gender": "female"}, "qihu_tts")


@pytest.mark.asyncio
async def test_a_voice_id_already_taken_by_another_binding_keeps_the_first(store: ModelConfigStore, seeded: AppConfig, key_env: str, stub_adapters: None) -> None:
    first = await _tool_channel(store, "360 语音合成-甲", "sse_tts")
    second = await _tool_channel(store, "360 语音合成-乙", "sse_tts")
    keeper = await store.create_binding(channel_id=first["id"], capability="tts", name="甲的 Vivi", upstream_model="zh_female_vv_uranus_bigtts", params={"gender": "female"})
    await store.create_binding(channel_id=second["id"], capability="tts", name="乙的 Vivi", upstream_model="zh_female_vv_uranus_bigtts", params={"gender": "female"})

    snapshot = await build_registry_snapshot(get_session_factory(), seeded)

    assert [t.binding_id for t in snapshot.capabilities["tts"]] == [keeper["id"]]
    assert any("乙的 Vivi" in warning and "甲的 Vivi" in warning for warning in snapshot.warnings), "提醒要点名是哪两条"


@pytest.mark.asyncio
async def test_two_bindings_with_the_same_display_name_do_not_slip_past_the_voice_id_check(store: ModelConfigStore, seeded: AppConfig, key_env: str, stub_adapters: None) -> None:
    """绑定的显示名在库里不唯一：两个渠道、同一个预设、同一个音色的两条绑定音色 id 相同，按名字判重会以为是自己而双双放行——
    分发时只有先命中的那条能合成，另一条被静默吞掉。按绑定 id 判重，提醒里仍点名。"""
    first = await _tool_channel(store, "360 语音合成-甲", "sse_tts")
    second = await _tool_channel(store, "360 语音合成-乙", "sse_tts")
    keeper = await store.create_binding(channel_id=first["id"], capability="tts", name="Vivi", upstream_model="zh_female_vv_uranus_bigtts", params={"gender": "female"})
    await store.create_binding(channel_id=second["id"], capability="tts", name="Vivi", upstream_model="zh_female_vv_uranus_bigtts", params={"gender": "female"})

    snapshot = await build_registry_snapshot(get_session_factory(), seeded)

    assert [t.binding_id for t in snapshot.capabilities["tts"]] == [keeper["id"]]
    assert any("Vivi" in warning and keeper["id"] in warning for warning in snapshot.warnings), "两条同名：提醒里带上先占住的那条的 id，才分得清是哪一条"


def test_voice_ids_are_namespaced_by_preset_or_channel() -> None:
    """TTS 组合目前都带预设；将来有了「任意预设」的 TTS 组合，没填预设的渠道按渠道 id 取前缀，音色 id 之间不会撞。"""
    assert voice_namespace("qihu", "abcdef12-3456") == "qihu"
    assert voice_namespace(None, "abcdef12-3456") == "channel-abcdef12"
    assert channel_voice_id("qihu", "speaker-1") == "qihu:speaker-1"
    assert channel_voice_id("qihu", "qihu:speaker-1") == "qihu:speaker-1", "管理员连前缀一起填了就不重复加"


@pytest.mark.asyncio
async def test_a_tts_channel_whose_preset_was_removed_is_not_dispatched(store: ModelConfigStore, seeded: AppConfig, key_env: str, stub_adapters: None) -> None:
    import sqlalchemy as sa

    tts = await _tool_channel(store, "360 语音合成", "sse_tts")
    await store.create_binding(channel_id=tts["id"], capability="tts", name="Vivi", upstream_model="zh_female_vv_uranus_bigtts", params={"gender": "female"})
    async with get_session_factory()() as session:  # 写入口要求渠道带预设，这里直接改库造出「预设被摘掉」的存量渠道
        await session.execute(sa.text("UPDATE model_channels SET preset = NULL WHERE id = :id"), {"id": tts["id"]})
        await session.commit()

    snapshot = await build_registry_snapshot(get_session_factory(), seeded)

    assert "tts" not in snapshot.capabilities, "SSE TTS 只在 360 预设下登记：预设没了就没有可用的组合"
    assert any("Vivi" in warning and "已不支持这个能力" in warning for warning in snapshot.warnings)


def test_a_dispatch_target_does_not_print_its_credential() -> None:
    target = DispatchTarget(
        binding_id="b",
        name="n",
        capability="search",
        channel_id="c",
        channel_name="360",
        protocol_family="json_search",
        preset="qihu",
        base_url=None,
        api_key="sk-do-not-print-1234567890",
        upstream_model="aiso-pro",
        params={},
        visible_to_users=False,
        pricing_provider="qihu_search",
        voice_id=None,
    )

    assert "sk-do-not-print" not in repr(target), "分发对象会被打进日志 / 异常栈：凭据不进 repr"


# ---------------------------------------------------------------------------
# 读侧：名册时钟
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture()
async def clock_app():
    app = FastAPI()
    try:
        yield app
    finally:
        await clock.stop_registry_clock(app)
        clock.reset_registry_state()


@pytest.mark.asyncio
async def test_capability_targets_follow_the_clock(store: ModelConfigStore, seeded: AppConfig, key_env: str, stub_adapters: None, clock_app: FastAPI) -> None:
    search = await _tool_channel(store, "360 搜索", "json_search")
    binding = await store.create_binding(channel_id=search["id"], capability="search", name="360 智搜", upstream_model="aiso-pro")

    assert clock.capability_targets("search") == (), "时钟没起：没有分发目标"
    set_app_config(seeded)
    await clock.start_registry_clock(clock_app, seeded)
    assert [t.binding_id for t in clock.capability_targets("search")] == [binding["id"]]
    assert clock.capability_targets("tts") == (), "没有启用的音色绑定就是空，不是 None"

    await store.update_binding(binding["id"], version=binding["version"], patch={"enabled": False})
    assert await clock.refresh_if_stale(seeded) is True
    assert clock.capability_targets("search") == (), "停用之后下一次刷新就摘掉——热生效"

    await clock.stop_registry_clock(clock_app)
    assert clock.capability_targets("search") == (), "停机之后读侧不再暴露分发目标"


@pytest.mark.asyncio
async def test_a_binding_endpoint_override_is_taken_out_of_the_dispatch_params(store: ModelConfigStore, seeded: AppConfig, key_env: str, stub_adapters: None, clock_app: FastAPI) -> None:
    """绑定参数里的端点覆盖只落在 ``target.base_url`` 上：两种写法都从参数里取走（与对话模型那条路径同一个口径），
    不留一份与 ``target.base_url`` 并存的配置源。"""
    search = await _tool_channel(store, "360 搜索", "json_search")
    await store.create_binding(
        channel_id=search["id"], capability="search", name="360 智搜", upstream_model="aiso-pro", params={"base_url": "https://proxy.example/v1", "api_base": "https://stale.example/v1", "pricing_provider": "qihu_search"}
    )
    set_app_config(seeded)
    await clock.start_registry_clock(clock_app, seeded)

    (target,) = clock.capability_targets("search")

    assert target.base_url == "https://proxy.example/v1"
    assert target.params == {"pricing_provider": "qihu_search"}, "端点键不再留在参数里；别的参数原样带过去"


@pytest.mark.asyncio
async def test_the_yaml_switch_exposes_no_dispatch_targets(store: ModelConfigStore, seeded: AppConfig, key_env: str, stub_adapters: None, clock_app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    """回滚开关是整个名册的开关：yaml 模式下库里配了搜索 / 抓取 / 语音识别也不分发（工具回到 tools 段、ASR 不挂载）。"""
    monkeypatch.setenv("MODEL_REGISTRY_SOURCE", "yaml")
    search = await _tool_channel(store, "360 搜索", "json_search")
    await store.create_binding(channel_id=search["id"], capability="search", name="360 智搜", upstream_model="aiso-pro")
    asr = await _tool_channel(store, "360 语音识别", "json_asr")
    await store.create_binding(channel_id=asr["id"], capability="asr", name="360 识别", upstream_model="volcengine/asr-turbo")

    await clock.start_registry_clock(clock_app, seeded)

    assert clock.registry_source() == "yaml"
    assert clock.capability_targets("search") == () and clock.capability_targets("asr") == ()


# ---------------------------------------------------------------------------
# 批次 3：DeepSeek 的五个组合
# ---------------------------------------------------------------------------

DEEPSEEK_FAMILIES = ("json_search", "json_fetch", "multipart_ocr", "stream_tts", "multipart_asr")


@pytest.mark.parametrize(
    ("capability", "family", "params_model", "provider"),
    [
        ("search", "json_search", SearchDeepSeekParams, "deepseek_search"),
        ("fetch", "json_fetch", FreeParams, "deepseek_fetch"),
        ("ocr", "multipart_ocr", OcrDeepSeekParams, "deepseek_ocr"),
        ("tts", "stream_tts", TTSDeepSeekVoiceParams, "deepseek_tts"),
        ("asr", "multipart_asr", FreeParams, "deepseek_asr"),
    ],
)
def test_deepseek_tool_combos_are_buildable(capability: str, family: str, params_model, provider: str) -> None:
    combo = find_combo(capability, family, "deepseek")
    assert combo is not None, "批次 3 登记的五个 DeepSeek 组合要能建绑定"
    assert combo.pricing_provider == provider, "成本账本里的 provider 键跟着组合走"
    assert combo.params_model is params_model
    assert set(PRESETS["deepseek"].families) >= {family for family in DEEPSEEK_FAMILIES}, "渠道表单里选得到这几个协议族"


def test_deepseek_combos_do_not_imply_other_presets_or_families() -> None:
    # 同一个协议族换一个预设（如 360 的 json_search）不跟着成立；同一个预设换一个协议族也不成立
    assert find_combo("fetch", "json_fetch", "qihu") is None and find_combo("ocr", "multipart_ocr", "qihu") is None
    assert find_combo("tts", "sse_tts", "deepseek") is None and find_combo("asr", "json_asr", "deepseek") is None
    assert find_combo("search", "json_search", None) is None, "json_search 没有不限预设的组合"


def test_deepseek_params_stay_inside_the_documented_range() -> None:
    assert validate_params("search", "json_search", "deepseek", {"count": 50, "need_content": True}) == {"count": 50, "need_content": True}
    assert validate_params("search", "json_search", "deepseek", None) == {}, "不填就都是默认值，不往库里写"
    for bad in ({"count": 51}, {"count": 0}):
        with pytest.raises(InvalidInput):
            validate_params("search", "json_search", "deepseek", bad)
    assert validate_params("ocr", "multipart_ocr", "deepseek", {"purpose": "rich_layout_recognition"}) == {"purpose": "rich_layout_recognition"}
    with pytest.raises(InvalidInput):
        validate_params("ocr", "multipart_ocr", "deepseek", {"purpose": "layout_v3"})
    with pytest.raises(InvalidInput):
        validate_params("tts", "stream_tts", "deepseek", {"gender": "female", "transport": "grpc"}), "传输只有 rest / ws 两档"
    with pytest.raises(InvalidInput):
        validate_params("tts", "stream_tts", "deepseek", {"locale": "zh-CN"}), "性别必填：选择器的分组靠它"


def test_deepseek_tts_params_have_no_speed_or_model_of_their_own() -> None:
    """DeepSeek 的 TTS 没有语速参数、也没有合成模型：参数 schema 不该带着 360 / 火山那两个会让人以为生效的字段。"""
    assert set(TTSDeepSeekVoiceParams.model_fields) == {"locale", "gender", "concurrency", "transport"}
    assert TTSDeepSeekVoiceParams.model_fields["gender"].is_required(), "性别必填：选择器的分组靠它"


def test_pricing_provider_follows_the_deepseek_combo() -> None:
    combos = (("json_search", "search", "deepseek_search"), ("json_fetch", "fetch", "deepseek_fetch"), ("multipart_ocr", "ocr", "deepseek_ocr"), ("stream_tts", "tts", "deepseek_tts"), ("multipart_asr", "asr", "deepseek_asr"))
    for family, capability, provider in combos:
        assert default_pricing_provider(capability, {}, protocol_family=family, preset="deepseek") == provider


def test_tools_without_an_upstream_model_treat_it_as_a_display_label() -> None:
    """DeepSeek 的搜索 / 抓取 / 文档识别 / 语音识别没有模型档位：上游模型一栏只是显示名，可以带空白、不按模型 id 查价。"""
    for family, capability in (("json_search", "search"), ("json_fetch", "fetch"), ("multipart_ocr", "ocr"), ("multipart_asr", "asr")):
        assert find_combo(capability, family, "deepseek").model_is_label is True, (family, capability)
    # 有真模型 / 音色 id 的组合照旧从严
    assert find_combo("asr", "json_asr", "qihu").model_is_label is False
    assert find_combo("tts", "stream_tts", "deepseek").model_is_label is False, "音色 id 要发给上游"
    # 360 智搜把 upstream_model 当 ref_prom 发出去、360 网页分析当 model 发出去：不是显示名（2026-12-10 订正错标）
    assert find_combo("search", "json_search", "qihu").model_is_label is False
    assert find_combo("fetch", "chat_browser", "qihu").model_is_label is False


def test_combos_that_need_a_real_model_id_say_what_to_fill() -> None:
    """要管理员填真实 id 的组合都得有一条「填什么」的提示（取自各自 adapter 的 docstring）。"""
    hints = {
        ("asr", "json_asr", "qihu"): "volcengine/asr-turbo",
        ("tts", "sse_tts", "qihu"): "zh_female_vv_uranus_bigtts",
        ("fetch", "chat_browser", "qihu"): "360gpt-pro",
        ("tts", "openspeech_tts", "volcengine"): "speaker",
        ("search", "json_search", "qihu"): "aiso-pro",
        ("tts", "stream_tts", "deepseek"): "stella",
    }
    for key, example in hints.items():
        combo = find_combo(*key)
        assert combo.model_is_label is False, key
        assert any(example in note for note in combo.notes), f"{key} 的 notes 里没有 {example!r}"


# ---------------------------------------------------------------------------
# 批次 4：豆包的三个组合
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("capability", "family", "preset", "params_model", "provider"),
    [
        ("search", "json_search", "volcengine_search", SearchVolcengineParams, "doubao_search"),
        ("fetch", "json_fetch", "volcengine_search", FreeParams, "doubao_fetch"),
        ("asr", "ws_asr", "volcengine", ASRVolcengineParams, "doubao_asr"),
    ],
)
def test_doubao_tool_combos_are_buildable(capability: str, family: str, preset: str, params_model, provider: str) -> None:
    combo = find_combo(capability, family, preset)
    assert combo is not None, "批次 4 登记的三个豆包组合要能建绑定"
    assert combo.pricing_provider == provider, "成本账本里的 provider 键跟着组合走"
    assert combo.params_model is params_model
    assert combo.model_is_label is True, "三个都没有模型档位：上游模型一栏只是显示名"
    assert combo.unmetered is False, "按次 / 按时长计费：进成本账本"
    assert family in PRESETS[preset].families, "渠道表单里选得到这个协议族"
    validate_channel_shape(family, preset)


def test_doubao_combos_do_not_imply_other_presets_or_families() -> None:
    # 豆包搜索与语音是两个控制台、两把 Key：预设之间不互通
    assert find_combo("search", "json_search", "volcengine") is None and find_combo("fetch", "json_fetch", "volcengine") is None
    assert find_combo("asr", "ws_asr", "volcengine_search") is None and find_combo("tts", "openspeech_tts", "volcengine_search") is None
    with pytest.raises(InvalidInput) as exc:
        validate_channel_shape("ws_asr", "volcengine_search")
    assert exc.value.code == "no_capability_for_channel"


def test_doubao_presets_point_at_their_own_host_and_key() -> None:
    """搜索 / 网页解析用的是豆包搜索控制台另发的 Bearer Key；实时识别沿用语音控制台那把 X-Api-Key——与 openspeech TTS
    同一个主机、同一个预设，所以同一条火山渠道上既能建音色绑定也能建识别绑定。"""
    search = PRESETS["volcengine_search"]
    assert (search.default_base_url, search.auth_style, search.suggested_env_var) == ("https://open.feedcoopapi.com", "bearer", "VOLCENGINE_SEARCH_API_KEY")
    assert PRESETS["volcengine"].families == ("openspeech_tts", "ws_asr")
    assert (PRESETS["volcengine"].suggested_env_var, PRESETS["volcengine"].default_base_url) == ("VOLCENGINE_VOICE_ACCESS_KEY", "https://openspeech.bytedance.com")


def test_doubao_params_stay_inside_the_documented_range() -> None:
    search = {"count": 50, "sites": "example.com, docs.example.com", "content_format": "markdown", "query_rewrite": True, "need_content": True}
    assert validate_params("search", "json_search", "volcengine_search", search) == search
    assert validate_params("search", "json_search", "volcengine_search", None) == {}, "不填就都是默认值，不往库里写"
    for bad in ({"count": 51}, {"count": 0}, {"content_format": "html"}, {"sites": " , "}, {"sites": ",".join(f"s{i}.example" for i in range(21))}):
        with pytest.raises(InvalidInput):
            validate_params("search", "json_search", "volcengine_search", bad)
    asr = {"send_mode": "fast", "delay": "low", "show_words_timestamps": True, "silence_duration_ms": 5000}
    assert validate_params("asr", "ws_asr", "volcengine", asr) == asr
    for bad in ({"send_mode": "turbo"}, {"delay": "ultra"}, {"silence_duration_ms": 99}, {"silence_duration_ms": 5001}):
        with pytest.raises(InvalidInput):
            validate_params("asr", "ws_asr", "volcengine", bad)


def test_doubao_params_are_all_fields_the_console_form_can_render() -> None:
    """控制台的参数表单只认得标量与枚举：站点过滤写成逗号分隔的一个字符串，不是字符串数组（表单渲染不了，只能当裸 JSON 编辑）。"""
    kinds = {
        (combo.params_model.__name__, name, prop.get("type") or prop["anyOf"][0].get("type"))
        for combo in COMBOS
        if combo.params_model in (SearchVolcengineParams, ASRVolcengineParams)
        for name, prop in combo.params_model.model_json_schema()["properties"].items()
    }
    assert {kind for _, _, kind in kinds} <= {"boolean", "integer", "string"} and len(kinds) == len(SearchVolcengineParams.model_fields) + len(ASRVolcengineParams.model_fields)
    assert ("SearchVolcengineParams", "sites", "string") in kinds, "站点过滤是一个字符串，不是数组"


def test_pricing_provider_follows_the_doubao_combo() -> None:
    combos = (("json_search", "search", "volcengine_search", "doubao_search"), ("json_fetch", "fetch", "volcengine_search", "doubao_fetch"), ("ws_asr", "asr", "volcengine", "doubao_asr"))
    for family, capability, preset, provider in combos:
        assert default_pricing_provider(capability, {}, protocol_family=family, preset=preset) == provider
