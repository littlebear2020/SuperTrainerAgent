"""model-config 批次 2：渠道音色——库里的 TTS 绑定以音色的身份进选择器，合成按绑定走。

计划「音色目录」与「音色准入与默认音色」两条（验证清单里「音色 / 媒体类型 / 计价归因」那一组）：

- 静态 ``CURATED_VOICES`` 恒为 4 条内置豆包音色，库音色**不并进去**；合并视图 ``list_voices()`` 是五键 dict，
  内置 + 上架（``visible_to_users``）的渠道音色；
- 准入与默认一起改：``ensure_voice_id_supported`` 认上架的渠道音色，``resolve_default_voice`` 在豆包不可用时能退到渠道音色；
  ``DOUBAO_TTS_ENABLED_SPEAKERS`` / ``DOUBAO_TTS_DEFAULT_SPEAKER`` 只管豆包那一段；
- 计价归因按绑定解析：``_cost_resolve_prices`` 不再拿「既非 doubao 也非 qihu」兜底进任何真实渠道的价目；
  ``_tts_concurrency`` 按绑定的限流档位；
- 合成分发：渠道音色走 ``tts_bridge``（adapter + 一行 ``synthesize_sse`` 账本），豆包与克隆照旧走原路径；ViMax 的旁白
  合成还不认渠道音色，各入口在付费前拒绝。

adapter 用桩，上游一个请求都不发；测试里的密钥值都是现场生成的占位串。
"""

from __future__ import annotations

import json
import logging
import secrets as pysecrets
import typing
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient

from app.gateway._shared import voice_catalog
from app.gateway.model_config import adapters, tts_bridge
from app.gateway.model_config import registry_clock as clock
from app.gateway.model_config.adapters.base import Adapter, AdapterError, Speech
from app.gateway.model_config.schemas import SSE_TTS
from app.gateway.model_config.store import ModelConfigStore
from app.gateway.routers import video_gen as vg_router
from app.gateway.routers.voice_twin import list_preset_voices
from app.gateway.video_gen import service as vg_service
from app.gateway.video_gen.orchestration import tts as orchestration_tts
from app.gateway.video_gen.orchestration import voices
from deerflow.config.app_config import AppConfig, reset_app_config, set_app_config
from deerflow.persistence.engine import close_engine, get_session_factory, init_engine
from deerflow.persistence.external_api_calls.model import ExternalApiCallRow

VOICE = "qihu:zh_female_vv_uranus_bigtts"
SPEAKER = "zh_female_vv_uranus_bigtts"
STATIC_IDS = [voice.id for voice in voice_catalog.CURATED_VOICES]
RAW: dict[str, Any] = {"sandbox": {"use": "local"}, "models": [{"name": "m-a", "use": "deerflow.models.patched_openai:PatchedChatOpenAI", "model": "up-a", "api_key": "$MC_TEST_360_KEY"}]}


def _audio(text: str) -> bytes:
    """桩 adapter 的「音频」：前缀加原文，断言时看得出是哪一次合成的产物。"""
    return b"ID3" + text.encode()


class _StubTTS(Adapter):
    """记下调用；``script`` 里排着每次调用的结局（异常就抛）。"""

    calls: list[dict[str, Any]] = []
    script: list[BaseException] = []
    #: 让桩报一个「上游实际计费的字符数」；None = 上游没有单独的口径
    billed: int | None = None

    async def synthesize(self, text: str, *, speed: float = 1.0, output_format: str = "mp3", section_id: str | None = None, emotion: str | None = None) -> Speech:
        _StubTTS.calls.append({"text": text, "speed": speed, "output_format": output_format, "section_id": section_id, "emotion": emotion, "binding": self.target.name})
        if _StubTTS.script:
            raise _StubTTS.script.pop(0)
        return Speech(audio=_audio(text), audio_format=output_format, words=({"word": "你", "startTime": 0.1, "endTime": 0.3, "confidence": 0.9},), billable_chars=_StubTTS.billed)


@pytest_asyncio.fixture()
async def db(tmp_path):
    await init_engine("sqlite", url=f"sqlite+aiosqlite:///{tmp_path / 'voices.db'}", sqlite_dir=str(tmp_path))
    try:
        yield get_session_factory()
    finally:
        await close_engine()


@pytest.fixture(autouse=True)
def clean_state(monkeypatch: pytest.MonkeyPatch) -> str:
    """每次从干净的名册与 env 起步：豆包 key、白名单、默认 speaker 都不设。"""
    value = "sk-360-" + pysecrets.token_hex(8)
    monkeypatch.setenv("MC_TEST_360_KEY", value)
    for name in ("VOLCENGINE_VOICE_ACCESS_KEY", "DOUBAO_TTS_ENABLED_SPEAKERS", "DOUBAO_TTS_DEFAULT_SPEAKER", "MODEL_REGISTRY_SOURCE"):
        monkeypatch.delenv(name, raising=False)
    clock.reset_registry_state()
    _StubTTS.calls.clear()
    _StubTTS.script.clear()
    _StubTTS.billed = None
    monkeypatch.setitem(adapters.ADAPTERS, (SSE_TTS, "qihu"), _StubTTS)
    monkeypatch.setattr(orchestration_tts, "_get_audio_duration", lambda path: 1.5)
    monkeypatch.setattr(tts_bridge, "RETRY_WAIT_SECONDS", 0)
    yield value
    clock.reset_registry_state()
    reset_app_config()
    _StubTTS.calls.clear()
    _StubTTS.script.clear()


@pytest.fixture()
def store(db) -> ModelConfigStore:
    return ModelConfigStore(db, actor="admin-1")


@pytest_asyncio.fixture()
async def seeded(store: ModelConfigStore) -> AppConfig:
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


async def _tts_binding(store: ModelConfigStore, name: str, *, speaker: str = SPEAKER, visible: bool = True, params: dict | None = None, priority: int | None = None, locale: str = "zh-CN") -> dict:
    channel = await store.create_channel(name=f"360 TTS · {name}", protocol_family=SSE_TTS, preset="qihu", base_url="https://api.360.cn/v1")
    await store.add_credential(channel["id"], source="env", env_var="MC_TEST_360_KEY")
    return await store.create_binding(channel_id=channel["id"], capability="tts", name=name, upstream_model=speaker, params={"gender": "female", "locale": locale, **(params or {})}, priority=priority, visible_to_users=visible)


async def _start(config: AppConfig, clock_app: FastAPI) -> None:
    set_app_config(config)
    await clock.start_registry_clock(clock_app, config)


async def _rows(model) -> list:
    import sqlalchemy as sa

    async with get_session_factory()() as session:
        return list((await session.execute(sa.select(model))).scalars().all())


def _channel_voice(name: str = "360 女声", *, locale: str = "zh-CN", gender: str = "Female", provider: str = "qihu", speaker: str = SPEAKER) -> dict[str, str]:
    return {"id": f"{provider}:{speaker}", "name": name, "locale": locale, "gender": gender, "provider": provider}


# ---------------------------------------------------------------------------
# 合并视图
# ---------------------------------------------------------------------------


def test_the_merged_view_is_the_static_catalog_when_the_registry_has_no_channel_voices() -> None:
    """名册里没有渠道音色（或名册不取自库）时，合并视图就是那 4 条内置豆包音色——迁移零行为变化。"""
    merged = voices.list_voices()

    assert merged == voices.CURATED_VOICES
    assert [voice["id"] for voice in merged] == STATIC_IDS, "list_voices() ⊇ 静态列表"
    for voice in merged:
        assert set(voice) == {"id", "name", "locale", "gender", "provider"}


@pytest.mark.asyncio
async def test_list_voices_adds_listed_channel_voices_without_touching_the_static_lists(store: ModelConfigStore, seeded: AppConfig, clock_app: FastAPI) -> None:
    await _tts_binding(store, "360 女声")
    await _tts_binding(store, "还在调的男声", speaker="zh_male_m191_uranus_bigtts", visible=False, params={"gender": "male"})
    await _start(seeded, clock_app)

    merged = voices.list_voices()

    assert merged[:4] == voices.CURATED_VOICES, "内置的排在前面，原样不动"
    assert merged[4:] == [_channel_voice("360 女声")], "没上架的不进用户可见目录"
    assert len(voices.CURATED_VOICES) == 4 and len(voice_catalog.CURATED_VOICES) == 4, "库音色不并进模块级静态列表"
    for voice in merged:
        assert set(voice) == {"id", "name", "locale", "gender", "provider"}


@pytest.mark.asyncio
async def test_list_voices_can_leave_out_the_doubao_section(store: ModelConfigStore, seeded: AppConfig, clock_app: FastAPI) -> None:
    """豆包客户端没配好的调用方（视频 /voices、音色工坊）只带渠道音色那一段。"""
    await _tts_binding(store, "360 女声")
    await _start(seeded, clock_app)

    assert [voice["id"] for voice in voices.list_voices(doubao_ready=False)] == [VOICE]


@pytest.mark.asyncio
async def test_the_doubao_whitelist_env_does_not_touch_channel_voices(store: ModelConfigStore, seeded: AppConfig, clock_app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOUBAO_TTS_ENABLED_SPEAKERS", "zh_male_m191_uranus_bigtts")
    await _tts_binding(store, "360 女声")
    await _start(seeded, clock_app)

    ids = [voice["id"] for voice in voices.list_voices()]

    assert ids == ["doubao:zh_male_m191_uranus_bigtts", VOICE], "白名单只过滤豆包那一段：管理员配了渠道音色，不能因为 env 不匹配而看不见"


@pytest.mark.asyncio
async def test_disabling_a_binding_removes_its_voice_on_the_next_refresh(store: ModelConfigStore, seeded: AppConfig, clock_app: FastAPI) -> None:
    binding = await _tts_binding(store, "360 女声")
    await _start(seeded, clock_app)
    assert [voice["id"] for voice in voices.list_voices(doubao_ready=False)] == [VOICE]

    await store.update_binding(binding["id"], version=binding["version"], patch={"enabled": False})
    assert await clock.refresh_if_stale(seeded) is True

    assert voices.list_voices(doubao_ready=False) == []
    with pytest.raises(ValueError, match="已停用或不存在"):
        voice_catalog.ensure_voice_id_supported(VOICE)


@pytest.mark.asyncio
async def test_in_yaml_mode_no_channel_voice_is_listed_or_usable(store: ModelConfigStore, seeded: AppConfig, clock_app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    """回滚开关管整个名册：yaml 模式下库里配了音色也不进目录、不可用，合成回到原来的单通道。"""
    monkeypatch.setenv("MODEL_REGISTRY_SOURCE", "yaml")
    await _tts_binding(store, "360 女声")
    await _start(seeded, clock_app)

    assert voices.list_voices() == voices.CURATED_VOICES
    with pytest.raises(ValueError, match="已停用或不存在"):
        voice_catalog.ensure_voice_id_supported(VOICE)


# ---------------------------------------------------------------------------
# 准入与查目录
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ensure_voice_id_supported_accepts_listed_channel_voices_only(store: ModelConfigStore, seeded: AppConfig, clock_app: FastAPI) -> None:
    await _tts_binding(store, "360 女声")
    await _tts_binding(store, "没上架的", speaker="zh_female_other_bigtts", visible=False)
    await _start(seeded, clock_app)

    voice_catalog.ensure_voice_id_supported(VOICE)  # 上架的：可用
    with pytest.raises(ValueError, match="未上架"):
        voice_catalog.ensure_voice_id_supported("qihu:zh_female_other_bigtts")
    # 形状像渠道音色却不在名册里 = 那条绑定被停用了：准入处就说清楚
    with pytest.raises(ValueError, match="已停用或不存在"):
        voice_catalog.ensure_voice_id_supported("qihu:zh_female_never_bound")
    voice_catalog.ensure_voice_id_supported("nobody:zh_female")  # 完全陌生的 id 与原来一致：这里不拦，下游按「不支持」处理
    # 既有口径不变
    with pytest.raises(ValueError, match="已停用"):
        voice_catalog.ensure_voice_id_supported("preset:146")
    with pytest.raises(ValueError, match="已停用"):
        voice_catalog.ensure_voice_id_supported("zh-CN-YunjianNeural")
    with pytest.raises(ValueError):
        voice_catalog.ensure_voice_id_supported("doubao:zh_female_not_in_catalog")
    voice_catalog.ensure_voice_id_supported("clone:S_1")


@pytest.mark.asyncio
async def test_get_catalog_voice_finds_static_and_channel_voices(store: ModelConfigStore, seeded: AppConfig, clock_app: FastAPI) -> None:
    await _tts_binding(store, "360 女声")
    await _start(seeded, clock_app)

    assert voice_catalog.get_catalog_voice(STATIC_IDS[0]) is voice_catalog.CURATED_VOICES[0]
    assert voice_catalog.get_catalog_voice(VOICE) == _channel_voice("360 女声")
    assert voice_catalog.get_catalog_voice("clone:S_1") is None
    assert typing.get_args(voice_catalog.VoiceProvider) == ("doubao",), "静态目录的 provider 类型不扩"


# ---------------------------------------------------------------------------
# 默认音色
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_default_voice_stays_doubao_while_doubao_is_usable(store: ModelConfigStore, seeded: AppConfig, clock_app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VOLCENGINE_VOICE_ACCESS_KEY", "k")
    await _tts_binding(store, "360 女声")
    await _start(seeded, clock_app)

    assert voices.resolve_default_voice("zh", include_channel_voices=True) == "doubao:zh_female_vv_uranus_bigtts"
    assert voices.resolve_default_voice("zh") == "doubao:zh_female_vv_uranus_bigtts", "不带开关是原行为"
    assert voices.resolve_default_voice("en", include_channel_voices=True) is None, "语种表没扩：英文仍然没有默认音色"


@pytest.mark.asyncio
async def test_without_a_doubao_key_the_default_falls_to_the_top_listed_channel_voice_of_that_locale(store: ModelConfigStore, seeded: AppConfig, clock_app: FastAPI) -> None:
    """豆包没配 key 时它本来就合成不了：默认改指该语种下优先级最高的上架渠道音色。没带开关 / 语种对不上时回到豆包目录的第一条。"""
    await _tts_binding(store, "英文女声", speaker="en_female_a", locale="en-US", priority=1)
    await _tts_binding(store, "次选中文", speaker="zh_female_b", priority=3)
    await _tts_binding(store, "首选中文", speaker="zh_female_c", priority=2)
    await _tts_binding(store, "没上架的", speaker="zh_female_d", visible=False, priority=4)
    await _start(seeded, clock_app)

    assert voices.resolve_default_voice("zh", include_channel_voices=True) == "qihu:zh_female_c", "按优先级取第一条对得上语种的；没上架的不参与"
    assert voices.resolve_default_voice("zh") == "doubao:zh_female_vv_uranus_bigtts", "ViMax 走的那条：不带开关，仍是豆包"


@pytest.mark.asyncio
async def test_with_no_channel_voice_the_default_is_unchanged_even_without_a_doubao_key(seeded: AppConfig, clock_app: FastAPI) -> None:
    await _start(seeded, clock_app)

    assert voices.resolve_default_voice("zh", include_channel_voices=True) == "doubao:zh_female_vv_uranus_bigtts"


# ---------------------------------------------------------------------------
# 旁表：并发档位与价目键
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_concurrency_and_pricing_key_come_from_the_binding(store: ModelConfigStore, seeded: AppConfig, clock_app: FastAPI) -> None:
    await _tts_binding(store, "默认档", speaker="zh_female_a")
    await _tts_binding(store, "两并发", speaker="zh_female_b", params={"concurrency": 2}, priority=2)
    await _start(seeded, clock_app)

    assert tts_bridge.channel_voice_concurrency("qihu:zh_female_a") == 3, "留空按 3：付费云 TTS 的默认限流档位"
    assert tts_bridge.channel_voice_concurrency("qihu:zh_female_b") == 2
    assert tts_bridge.channel_voice_concurrency("doubao:zh_female_vv_uranus_bigtts") is None
    assert tts_bridge.channel_voice_pricing("qihu:zh_female_b") == ("qihu_tts", "zh_female_b")
    assert tts_bridge.channel_voice_pricing("qihu:zh_female_never_bound") is None
    # 六个函数里的第 6 个：视频链的并发跟着绑定走
    assert vg_service._tts_concurrency("qihu:zh_female_b") == 2
    assert vg_service._tts_concurrency("qihu:zh_female_a") == 3
    assert vg_service._tts_concurrency("doubao:zh_female_vv_uranus_bigtts") == 3
    assert vg_service._tts_concurrency("vt_abc123") == 5


@pytest.mark.asyncio
async def test_concurrency_raised_above_the_default_tier_warns_but_is_not_capped(store: ModelConfigStore, seeded: AppConfig, clock_app: FastAPI, caplog: pytest.LogCaptureFixture) -> None:
    """调高并发档位不拦（schema ``le=10``；DeepSeek 官方每账号 50 并发，拦掉会把合法档位挡在外面），但消费它的地方要留痕。

    付费云 TTS 有限流：高过上游档位会持续 429，而音色属于渠道、不换第二条绑定，同一条最多试 3 次后配音直接失败。
    默认档与往下调不告警——否则每个任务都刷一条没用的告警。
    """
    await _tts_binding(store, "默认档", speaker="zh_female_a")
    await _tts_binding(store, "两并发", speaker="zh_female_b", params={"concurrency": 2}, priority=2)
    await _tts_binding(store, "五并发", speaker="zh_female_c", params={"concurrency": 5}, priority=3)
    await _start(seeded, clock_app)

    def _warnings() -> list[str]:
        return [record.getMessage() for record in caplog.records if record.name == "app.gateway.model_config.tts_bridge" and record.levelno >= logging.WARNING]

    with caplog.at_level(logging.WARNING, logger="app.gateway.model_config.tts_bridge"):
        assert tts_bridge.channel_voice_concurrency("qihu:zh_female_a") == 3
        assert tts_bridge.channel_voice_concurrency("qihu:zh_female_b") == 2
        assert _warnings() == [], "默认档与往下调不告警"
        assert tts_bridge.channel_voice_concurrency("qihu:zh_female_c") == 5, "调高不拦：上游档位够宽时这是合法配置"
        messages = _warnings()
    assert len(messages) == 1, "高过默认档位要说一声"
    assert "qihu:zh_female_c" in messages[0] and "5" in messages[0], "告警里要能认出是哪条绑定、调的多少"


def test_cost_estimate_resolves_the_tts_price_by_binding_and_never_falls_into_a_real_channel(monkeypatch: pytest.MonkeyPatch) -> None:
    """计价归因：豆包 → doubao_tts；渠道音色 → 绑定的价目键；认不出来显式 unpriced——不再兜底进 edge。"""
    calls: list[tuple] = []
    monkeypatch.setattr("app.gateway._shared.media_pricing_resolver.resolve_media_price", lambda provider, model, media: (calls.append((provider, model, media)), {"unit": "per_request"})[1])
    monkeypatch.setattr("app.gateway.video_gen.service._resolve_vimax_backend_selection", lambda cfg, style=None: {"image_pricing_provider": "seedream-360", "video_pricing_provider": "seedance"})
    from app.gateway.routers.video_gen import _cost_resolve_prices

    for voice_id in ("doubao:zh_male_A", "qihu:zh_female_gone", "clone:S_1", None):
        _cost_resolve_prices({}, None, voice_id=voice_id)["tts"]

    assert [call for call in calls if call[2] == "tts"] == [("doubao_tts", None, "tts"), (None, None, "tts"), (None, None, "tts"), (None, None, "tts")], "兜底不得落进任何真实渠道的价目"


@pytest.mark.asyncio
async def test_cost_estimate_uses_the_bindings_price_key_for_a_channel_voice(store: ModelConfigStore, seeded: AppConfig, clock_app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple] = []
    monkeypatch.setattr("app.gateway._shared.media_pricing_resolver.resolve_media_price", lambda provider, model, media: (calls.append((provider, model, media)), None)[1])
    monkeypatch.setattr("app.gateway.video_gen.service._resolve_vimax_backend_selection", lambda cfg, style=None: {"image_pricing_provider": "seedream-360", "video_pricing_provider": "seedance"})
    await _tts_binding(store, "360 女声")
    await _start(seeded, clock_app)
    from app.gateway.routers.video_gen import _cost_resolve_prices

    _cost_resolve_prices({}, None, voice_id=VOICE)["tts"]

    assert calls[2] == ("qihu_tts", SPEAKER, "tts")


# ---------------------------------------------------------------------------
# 合成分发：tts_bridge
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_synthesizing_a_channel_voice_writes_the_audio_with_srt_and_meters_the_call(store: ModelConfigStore, seeded: AppConfig, clock_app: FastAPI, tmp_path: Path) -> None:
    await _tts_binding(store, "360 女声")
    await _start(seeded, clock_app)
    out = tmp_path / "audio" / "f-1.mp3"
    out.parent.mkdir()

    result = await tts_bridge.synthesize("你好", voice_id=VOICE, speed=1.2, output_path=str(out), section_id="s-1", emotion="平静")

    assert _StubTTS.calls == [{"text": "你好", "speed": 1.2, "output_format": "mp3", "section_id": "s-1", "emotion": "平静", "binding": "360 女声"}]
    assert out.read_bytes() == _audio("你好")
    assert (result.audio_path, result.duration, result.actual_voice_id, result.word_cues) == (str(out), 1.5, VOICE, [("你", 0.1, 0.3)])
    assert "你" in result.srt and "00:00:00,100 --> 00:00:00,300" in result.srt, "字级时间戳复用原路径的 SRT 生成"
    rows = [row for row in await _rows(ExternalApiCallRow) if row.method == "synthesize_sse"]
    assert [(row.provider, row.status, row.metadata_json["model"], row.metadata_json["char_count"]) for row in rows] == [("qihu_tts", "success", SPEAKER, 2)], "渠道音色的合成进成本账本"


@pytest.mark.asyncio
async def test_a_retryable_channel_failure_is_retried_and_metered_each_time(store: ModelConfigStore, seeded: AppConfig, clock_app: FastAPI, tmp_path: Path) -> None:
    await _tts_binding(store, "360 女声")
    await _start(seeded, clock_app)
    _StubTTS.script = [AdapterError("上游返回 HTTP 429", status_code=429, retryable=True)]
    out = tmp_path / "a.wav"

    result = await tts_bridge.synthesize("你好", voice_id=VOICE, output_path=str(out))

    assert out.read_bytes() == _audio("你好") and result.duration == 1.5
    assert _StubTTS.calls[1]["output_format"] == "wav", "落盘格式跟着输出路径的后缀走"
    rows = sorted((row for row in await _rows(ExternalApiCallRow) if row.method == "synthesize_sse"), key=lambda row: row.created_at)
    assert [(row.status, row.metadata_json.get("status_code")) for row in rows] == [("error", 429), ("success", None)], "每次尝试各记一行"


@pytest.mark.asyncio
async def test_the_ledger_records_the_character_count_the_channel_actually_bills(store: ModelConfigStore, seeded: AppConfig, clock_app: FastAPI, tmp_path: Path) -> None:
    """有的渠道按「中文一个字算两个计费字符」收费：账本要记它实际计费的字符数，成本页才估得准。"""
    await _tts_binding(store, "360 女声")
    await _start(seeded, clock_app)
    _StubTTS.billed = 14
    await tts_bridge.synthesize("你好，语音测试", voice_id=VOICE, output_path=str(tmp_path / "a.mp3"))
    _StubTTS.billed = None
    await tts_bridge.synthesize("你好，语音测试", voice_id=VOICE, output_path=str(tmp_path / "b.mp3"))

    rows = sorted((row for row in await _rows(ExternalApiCallRow) if row.method == "synthesize_sse"), key=lambda row: row.created_at)
    assert [row.metadata_json["char_count"] for row in rows] == [14, 7], "上游有自己的计费口径就用它，没有就按原文长度"


@pytest.mark.asyncio
async def test_a_non_retryable_channel_failure_is_not_retried(store: ModelConfigStore, seeded: AppConfig, clock_app: FastAPI, tmp_path: Path) -> None:
    await _tts_binding(store, "360 女声")
    await _start(seeded, clock_app)
    _StubTTS.script = [AdapterError("鉴权失败（HTTP 401）", status_code=401)]

    with pytest.raises(tts_bridge.TTSChannelError, match="鉴权失败") as refused:
        await tts_bridge.synthesize("你好", voice_id=VOICE, output_path=str(tmp_path / "a.mp3"))

    assert isinstance(refused.value, RuntimeError) and "鉴权失败" in str(refused.value)
    assert len(_StubTTS.calls) == 1
    assert not (tmp_path / "a.mp3").exists(), "失败不留半截文件"


@pytest.mark.asyncio
async def test_an_adapter_that_cannot_even_be_built_fails_as_a_channel_error(store: ModelConfigStore, seeded: AppConfig, clock_app: FastAPI, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """组合登记了、adapter 却接不上（分批落地时一头先到）：也是 TTSChannelError，不让 AdapterError 以原始形态穿出合成入口；
    没打上游，不记账。"""

    def unbuilt(target):
        raise AdapterError("协议族 sse_tts × 预设 qihu 的调用尚未接入。")

    monkeypatch.setattr(tts_bridge.adapters, "build", unbuilt)
    await _tts_binding(store, "360 女声")
    await _start(seeded, clock_app)

    with pytest.raises(tts_bridge.TTSChannelError, match="尚未接入"):
        await tts_bridge.synthesize("你好", voice_id=VOICE, output_path=str(tmp_path / "a.mp3"))

    assert not (tmp_path / "a.mp3").exists()
    assert [row for row in await _rows(ExternalApiCallRow) if row.method == "synthesize_sse"] == []


@pytest.mark.asyncio
async def test_a_volcengine_channel_voice_gets_the_same_retries_as_the_original_doubao_path(store: ModelConfigStore, seeded: AppConfig, clock_app: FastAPI, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """火山 openspeech 也以渠道音色的身份在名册里（目录外的 speaker 也能上架）。它的客户端抛自己的异常：
    翻译之前这些异常绕过重试环直接穿出——比原豆包路径（tenacity 3 次）还退化（评审第 2 轮）。"""
    import app.gateway.voice_twin.doubao_tts_client as client_module
    from app.gateway.voice_twin.doubao_tts_client import DoubaoTTSHTTPError

    channel = await store.create_channel(name="火山 TTS · 目录外音色", protocol_family="openspeech_tts", preset="volcengine", base_url="https://openspeech.bytedance.com")
    await store.add_credential(channel["id"], source="env", env_var="MC_TEST_360_KEY")
    await store.create_binding(channel_id=channel["id"], capability="tts", name="目录外女声", upstream_model="zh_female_outside_catalog", params={"gender": "female", "locale": "zh-CN"})
    await _start(seeded, clock_app)
    voice_id = "volcengine:zh_female_outside_catalog"
    calls: list[dict[str, Any]] = []
    script: list[BaseException] = [DoubaoTTSHTTPError(429, "rate limited"), TimeoutError()]

    class _FakeClient:
        def __init__(self, *, access_key: str) -> None:
            pass

        async def synthesize_sse_with_timestamps(self, **kwargs: Any):
            calls.append(kwargs)
            if script:
                raise script.pop(0)
            return _audio("你好"), []

    monkeypatch.setattr(client_module, "DoubaoTTSClient", _FakeClient)
    out = tmp_path / "a.mp3"

    result = await tts_bridge.synthesize("你好", voice_id=voice_id, output_path=str(out))

    assert (len(calls), out.read_bytes(), result.actual_voice_id, result.duration) == (3, _audio("你好"), voice_id, 1.5), "429、整调用超时各重试一次，第 3 次成功——与原豆包路径同一个次数"
    script[:] = [DoubaoTTSHTTPError(401, "denied")]
    calls.clear()

    with pytest.raises(tts_bridge.TTSChannelError, match="401"):
        await tts_bridge.synthesize("你好", voice_id=voice_id, output_path=str(tmp_path / "b.mp3"))

    assert len(calls) == 1 and not (tmp_path / "b.mp3").exists(), "鉴权失败不重试，也不留半截文件"
    assert await _rows(ExternalApiCallRow) == [], "客户端自己记账，桥不再记一遍"


@pytest.mark.asyncio
async def test_doubao_and_clone_voices_still_go_through_the_original_path(store: ModelConfigStore, seeded: AppConfig, clock_app: FastAPI, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    await _tts_binding(store, "360 女声")
    await _start(seeded, clock_app)
    seen: list[dict[str, Any]] = []

    async def original(text, *, voice_id, speed, output_path, section_id=None, emotion=None):
        seen.append({"text": text, "voice_id": voice_id, "speed": speed, "output_path": output_path, "section_id": section_id, "emotion": emotion})
        return orchestration_tts.TTSResult(audio_path=output_path, srt="", duration=1.0)

    monkeypatch.setattr(orchestration_tts, "synthesize", original)

    for voice_id in ("doubao:zh_female_vv_uranus_bigtts", "clone:S_1"):
        assert (await tts_bridge.synthesize("你好", voice_id=voice_id, speed=0.9, output_path=str(tmp_path / "a.mp3"), section_id="s")).duration == 1.0

    assert [call["voice_id"] for call in seen] == ["doubao:zh_female_vv_uranus_bigtts", "clone:S_1"] and seen[0]["speed"] == 0.9
    assert _StubTTS.calls == [] and await _rows(ExternalApiCallRow) == []


@pytest.mark.asyncio
async def test_forwarding_does_not_add_arguments_the_caller_did_not_pass(seeded: AppConfig, clock_app: FastAPI, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """既有用例与 conftest 用窄签名的桩打在 orchestration.tts.synthesize 上：没传的可选参数不往下传，桩照常生效（全量门禁抓到：多传 section_id / emotion 让 12 条用例转红）。"""
    await _start(seeded, clock_app)

    async def narrow(text, *, voice_id, speed, output_path):
        return orchestration_tts.TTSResult(audio_path=output_path, srt="", duration=0.2)

    monkeypatch.setattr(orchestration_tts, "synthesize", narrow)

    result = await tts_bridge.synthesize("你好", voice_id="doubao:zh_female_vv_uranus_bigtts", output_path=str(tmp_path / "a.mp3"))

    assert result.duration == 0.2, "窄签名的桩接得住：桥只转发调用点传了的参数"


def test_the_video_pipeline_synthesizes_through_the_bridge() -> None:
    """service 的三处合成入口都换成桥：留一处直连 orchestration.tts，渠道音色到了那里就是「不支持的音色 ID」。"""
    import inspect

    source = inspect.getsource(vg_service)

    assert "from .orchestration import tts as tts_mod" not in source, "合成入口不再直接拿 orchestration.tts"
    assert source.count("from app.gateway.model_config import tts_bridge as tts_mod") == 3
    assert tts_bridge.TTSResult is orchestration_tts.TTSResult, "桥给的是同一个结果类型：CAS 归位那几处 ctx.tts_mod.TTSResult 不用改"


# ---------------------------------------------------------------------------
# 消费方：视频 /voices、默认音色、试听；ViMax 的门
# ---------------------------------------------------------------------------


def _app(svc: Any = None) -> FastAPI:
    app = FastAPI()
    app.include_router(vg_router.router)
    if svc is not None:
        app.state.video_gen_service = svc
    return app


@pytest.mark.asyncio
async def test_the_voices_endpoints_serve_the_merged_view(store: ModelConfigStore, seeded: AppConfig, clock_app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    await _tts_binding(store, "360 女声")
    await _start(seeded, clock_app)
    async with AsyncClient(transport=ASGITransport(app=_app()), base_url="http://t") as client:
        no_key = (await client.get("/api/video/voices")).json()
        default = (await client.get("/api/video/voices/default", params={"lang": "zh"})).json()
        vimax_default = (await client.get("/api/video/voices/default", params={"lang": "zh", "task_type": "vimax"})).json()
        monkeypatch.setenv("VOLCENGINE_VOICE_ACCESS_KEY", "k")
        with_key = (await client.get("/api/video/voices")).json()
        english = (await client.get("/api/video/voices", params={"lang": "en"})).json()

    assert no_key == [_channel_voice("360 女声")], "豆包没配 key 就不列（合成不了），渠道音色照列"
    assert default == {"voice_id": VOICE} and vimax_default == {"voice_id": "doubao:zh_female_vv_uranus_bigtts"}, "ViMax 的默认仍是豆包"
    assert [voice["id"] for voice in with_key] == [*STATIC_IDS, VOICE]
    assert english == []


@pytest.mark.asyncio
async def test_previewing_a_channel_voice_synthesizes_through_the_bridge(store: ModelConfigStore, seeded: AppConfig, clock_app: FastAPI, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    await _tts_binding(store, "360 女声")
    await _start(seeded, clock_app)
    monkeypatch.setattr(vg_router, "get_paths", lambda: SimpleNamespace(base_dir=tmp_path))

    response = await vg_router.preview_voice(VOICE, text="试听一下")

    assert Path(response.path).read_bytes() == _audio("试听一下") and response.media_type == "audio/mpeg"
    assert _StubTTS.calls[0]["output_format"] == "mp3"
    cached = await vg_router.preview_voice(VOICE, text="试听一下")
    assert len(_StubTTS.calls) == 1 and Path(cached.path) == Path(response.path), "第二次命中缓存，不再合成"


def _fake_svc(*, task_type: str, payload: dict | None = None, storage: Path) -> SimpleNamespace:
    """最小 service 替身：get_task / submit 可观测，其余不触达。"""
    submitted = SimpleNamespace(id="n", user_id="u", domain="video", task_type=task_type, status="draft", progress=0, title="t", error_message=None, retry_count=0, dirty_frames=[], created_at=None, updated_at=None)
    task = SimpleNamespace(id="t1", task_type=task_type, status="draft", payload=json.dumps(payload or {}), result="{}", progress=10)
    return SimpleNamespace(repo=SimpleNamespace(get=AsyncMock(return_value=task), update=AsyncMock()), get_task=AsyncMock(return_value=task), submit=AsyncMock(return_value=submitted), _storage_dir=str(storage))


@pytest.mark.asyncio
async def test_vimax_refuses_channel_voices_before_any_paid_work(store: ModelConfigStore, seeded: AppConfig, clock_app: FastAPI, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """ViMax 的旁白合成还不认渠道音色：试听、新建、准备音频三个入口都在付费前拒绝，并说清楚为什么；别的任务类型照常放行。"""

    await _tts_binding(store, "360 女声")
    await _start(seeded, clock_app)
    monkeypatch.setattr(vg_router, "get_paths", lambda: SimpleNamespace(base_dir=tmp_path))

    with pytest.raises(HTTPException) as preview:
        await vg_router.preview_voice(VOICE, task_type="vimax")
    assert preview.value.status_code == 422 and "ViMax" in preview.value.detail

    vimax = _fake_svc(task_type="vimax", storage=tmp_path)
    stale = _fake_svc(task_type="vimax", payload={"voice_id": VOICE}, storage=tmp_path)
    async with AsyncClient(transport=ASGITransport(app=_app(vimax)), base_url="http://t") as client:
        created = await client.post("/api/video/create", json={"video_type": "vimax", "mode": "generate", "topic": "主题", "voice_id": VOICE})
    async with AsyncClient(transport=ASGITransport(app=_app(stale)), base_url="http://t") as client:
        audio = await client.post("/api/video/tasks/t1/generate-audio")
        edited = await client.put("/api/video/tasks/t1/storyboard/config", json={"voice_id": VOICE})
    vimax.submit.assert_not_awaited() and stale.submit.assert_not_awaited()
    assert (created.status_code, audio.status_code, edited.status_code) == (422, 422, 422), (created.text, audio.text, edited.text)
    for refused in (created, audio, edited):
        assert "ViMax" in refused.json()["detail"], refused.text

    other = _fake_svc(task_type="ai_image", storage=tmp_path)
    async with AsyncClient(transport=ASGITransport(app=_app(other)), base_url="http://t") as client:
        allowed = await client.post("/api/video/create", json={"video_type": "ai_image", "mode": "generate", "topic": "主题", "voice_id": VOICE})
    assert allowed.status_code == 200, allowed.text
    other.submit.assert_awaited_once()
    assert _StubTTS.calls == [], "拒绝发生在任何合成之前"


@pytest.mark.asyncio
async def test_the_service_gate_keeps_vimax_on_doubao(store: ModelConfigStore, seeded: AppConfig, clock_app: FastAPI) -> None:
    await _tts_binding(store, "360 女声")
    await _start(seeded, clock_app)
    service = SimpleNamespace(_resolve_voice_id=lambda payload_voice, course_project_id, *, user_id="default": payload_voice)

    video = vg_service.VideoGenService._resolve_voice_with_vimax_gate(service, "ai_video", {"lang": "zh"}, user_id="u")
    vimax = vg_service.VideoGenService._resolve_voice_with_vimax_gate(service, "vimax", {"lang": "zh"}, user_id="u")
    with pytest.raises(ValueError, match="ViMax"):
        vg_service.VideoGenService._resolve_voice_with_vimax_gate(service, "vimax", {"voice_id": VOICE}, user_id="u")
    kept = vg_service.VideoGenService._resolve_voice_with_vimax_gate(service, "ai_video", {"voice_id": VOICE}, user_id="u")

    assert video == (VOICE, "lang_default") and vimax == ("doubao:zh_female_vv_uranus_bigtts", "lang_default")
    assert kept == (VOICE, "task")
    import inspect

    source = inspect.getsource(vg_service)
    assert "ensure_vimax_allows_voice(voice_id)" in source and "ensure_vimax_allows_voice(_cfg_voice)" in source, "service 的两处门（解析音色、整帧重渲）都在"


@pytest.mark.asyncio
async def test_vimax_dialogue_pools_only_doubao_voices(store: ModelConfigStore, seeded: AppConfig, clock_app: FastAPI) -> None:
    from app.gateway.video_gen.engines.vimax import dialogue

    await _tts_binding(store, "360 女声")
    await _start(seeded, clock_app)

    assert "qihu:" not in " ".join(dialogue._zh_voice_pool("Female"))
    assert dialogue._zh_voice_pool("Female") == ["doubao:zh_female_vv_uranus_bigtts", "doubao:zh_female_yingyujiaoxue_uranus_bigtts"]


# ---------------------------------------------------------------------------
# 音色工坊：本期不接渠道音色
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_voice_twin_studio_does_not_list_channel_voices_yet(store: ModelConfigStore, seeded: AppConfig, clock_app: FastAPI) -> None:
    """工坊的生产路由（试听缓存路径、任务入口）只认 ``doubao:`` 前缀的云音色，那个文件不在本计划 allow 内。

    在它补上之前工坊不列渠道音色——列出来也试听不了、合成不了。渠道音色在视频链是通的（见上面的消费方用例）。
    """
    await _tts_binding(store, "360 女声")
    await _start(seeded, clock_app)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(voice_clone_service=SimpleNamespace(doubao_client=object()))))

    assert [voice["id"] for voice in await list_preset_voices(request)] == STATIC_IDS, "只有内置的 4 条豆包音色"
