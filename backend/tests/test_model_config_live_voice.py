"""渠道音色端到端的真实版本：新增渠道 + 上架音色 → 选择器可见、可作默认音色 → 真实合成一次（opt-in，付费）。

对应计划验证清单行为级第 5 条「音色端到端」。进程内桩的那条用例（``test_model_config_voices.py``）守着同一条路径；
这里把桩换成一个真实的 TTS 渠道：管理端写库 → 真实名册时钟的第一份快照 → 合并视图与默认音色 → ``tts_bridge``
真合成一个字数最少的片段 → 成本账本记一行。验的是「库里配的渠道真的能出声」——上游的音频形态与转码只有真调才看得出。

默认整文件跳过。要跑（DeepSeek 开放平台的 Bearer key，与对话模型同一把）：

    RUN_LIVE=1 MC_LIVE_DEEPSEEK_API_KEY=<key> \\
        cd backend && PYTHONPATH=. uv run pytest tests/test_model_config_live_voice.py -q --junitxml=/tmp/voice-live.xml

花费：只合成「你好」两个字——DeepSeek 按计费字符收费，中文一个字算两个（4 个计费字符），¥3 / 万 → 约 ¥0.0012。
重试关掉（``RETRY_ATTEMPTS=1``）：不管成败都只打一次上游。密钥只经环境变量进来：用例不打印它，上游报错先过 adapter
的擦除；账本行里只有 provider / 音色 id / 字符数。上游回报随用例属性落进 JUnit XML（``--junitxml``），回填 changelog 时用。
"""

from __future__ import annotations

import json
import os

import pytest
import pytest_asyncio
from fastapi import FastAPI

from app.gateway._shared import voice_catalog
from app.gateway.model_config import registry_clock as clock
from app.gateway.model_config import tts_bridge
from app.gateway.model_config.adapters import tts_deepseek
from app.gateway.model_config.store import ModelConfigStore
from app.gateway.video_gen.orchestration import voices
from deerflow.config.app_config import AppConfig, reset_app_config, set_app_config
from deerflow.persistence.engine import close_engine, get_session_factory, init_engine
from deerflow.persistence.external_api_calls.model import ExternalApiCallRow

KEY_ENV = "MC_LIVE_DEEPSEEK_API_KEY"

_skip_reason = None
if os.environ.get("RUN_LIVE", "").lower() not in ("1", "true"):
    _skip_reason = "Live channel-voice synthesis is opt-in — set RUN_LIVE=1 (one tiny paid synthesis)"
elif not os.environ.get(KEY_ENV):
    _skip_reason = f"RUN_LIVE=1 set but {KEY_ENV} is not set"
if _skip_reason:
    pytest.skip(_skip_reason, allow_module_level=True)

pytestmark = pytest.mark.live

TEXT = "你好"
VOICE_ID = "deepseek:stella"
STATIC_IDS = [voice.id for voice in voice_catalog.CURATED_VOICES]
#: 名册的第一条对话模型只是占位（这条用例不调它）；它的 key 引用一个不存在的变量，值随便给一个占位串
RAW: dict = {"sandbox": {"use": "local"}, "models": [{"name": "m-a", "use": "deerflow.models.patched_openai:PatchedChatOpenAI", "model": "up-a", "api_key": "$MC_LIVE_PLACEHOLDER_KEY"}]}


@pytest_asyncio.fixture()
async def db(tmp_path):
    await init_engine("sqlite", url=f"sqlite+aiosqlite:///{tmp_path / 'live-voice.db'}", sqlite_dir=str(tmp_path))
    try:
        yield get_session_factory()
    finally:
        await close_engine()


@pytest.fixture(autouse=True)
def clean_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """豆包的 key、白名单、默认 speaker 都不设：默认音色才会落到上架的渠道音色上。"""
    monkeypatch.setenv("MC_LIVE_PLACEHOLDER_KEY", "placeholder-not-a-real-key")
    for name in ("VOLCENGINE_VOICE_ACCESS_KEY", "DOUBAO_TTS_ENABLED_SPEAKERS", "DOUBAO_TTS_DEFAULT_SPEAKER", "MODEL_REGISTRY_SOURCE"):
        monkeypatch.delenv(name, raising=False)
    clock.reset_registry_state()
    # 不管成败都只打一次上游：这条用例的花费上限就是一个最短的片段
    monkeypatch.setattr(tts_bridge, "RETRY_ATTEMPTS", 1)
    yield
    clock.reset_registry_state()
    reset_app_config()


@pytest.fixture()
def store(db) -> ModelConfigStore:
    return ModelConfigStore(db, actor="admin-1")


async def _ledger(session_factory) -> list:
    import sqlalchemy as sa

    async with session_factory() as session:
        return list((await session.execute(sa.select(ExternalApiCallRow))).scalars().all())


@pytest.mark.asyncio
async def test_a_listed_channel_voice_is_visible_can_be_the_default_and_really_speaks(db, store: ModelConfigStore, tmp_path, record_property) -> None:
    config = AppConfig.model_validate(AppConfig.resolve_env_variables(RAW))
    await store.seed_if_needed(config=config, raw_yaml=RAW)

    # 管理员：建渠道、挂一条 env 凭据、上架一个音色
    channel = await store.create_channel(name="DeepSeek TTS", protocol_family="stream_tts", preset="deepseek", base_url="https://api.deepseek.com")
    await store.add_credential(channel["id"], source="env", env_var=KEY_ENV)
    binding = await store.create_binding(channel_id=channel["id"], capability="tts", name="DeepSeek 女声", upstream_model="stella", params={"gender": "female", "locale": "zh-CN"}, visible_to_users=True)

    app = FastAPI()
    try:
        set_app_config(config)
        await clock.start_registry_clock(app, config)  # 第一份快照在返回之前就绪，不依赖轮询时序
        assert [target.binding_id for target in clock.capability_targets("tts")] == [binding["id"]], "名册时钟暴露了这条音色绑定"

        # 用户侧：选择器里看得到、过得了准入；豆包没配 key 时它就是默认音色
        merged = voices.list_voices()
        record_property("live_voice_listed", [voice["id"] for voice in merged])
        assert [voice["id"] for voice in merged] == STATIC_IDS + [VOICE_ID], "合并视图 = 静态目录 + 上架的渠道音色，静态那 4 条不动"
        voice_catalog.ensure_voice_id_supported(VOICE_ID)
        default_voice = voices.resolve_default_voice("zh", include_channel_voices=True)
        assert default_voice == VOICE_ID, "豆包不可用时，默认落到该语种下优先级最高的上架渠道音色"

        # 真合成：一个字数最少的片段（要 mp3，视频链落盘的形态——上游只出 wav，要在网关里转码）
        out = tmp_path / "audio" / "live.mp3"
        out.parent.mkdir()
        result = await tts_bridge.synthesize(TEXT, voice_id=default_voice, speed=1.0, output_path=str(out))
        audio = out.read_bytes()
        record_property("live_voice_audio", {"bytes": len(audio), "duration": result.duration, "head": audio[:3].hex()})
        record_property("live_voice_srt_chars", len(result.srt))
        assert audio[:3] == b"ID3" or audio[0] == 0xFF, "转码后的 mp3 要有帧同步或 ID3 头"
        assert result.duration is not None and 0.3 < result.duration < 10, f"两个字的音频不该有这么长：{result.duration}"
        assert (result.actual_voice_id, result.word_cues) == (VOICE_ID, None), "这条上游不返回时间戳：没有字级提示"

        rows = [row for row in await _ledger(db) if row.method == "synthesize_sse"]
        record_property("live_voice_ledger", [(row.provider, row.status, row.metadata_json) for row in rows])
        assert [(row.provider, row.status, row.metadata_json["voice_id"], row.metadata_json["char_count"]) for row in rows] == [("deepseek_tts", "success", VOICE_ID, tts_deepseek.billable_chars(TEXT))], (
            "渠道音色的合成进成本账本，字符数按上游的计费口径"
        )
        assert rows[0].metadata_json["binding"] == "DeepSeek 女声"
        assert os.environ[KEY_ENV] not in json.dumps([row.metadata_json for row in rows], ensure_ascii=False), "账本里不出现密钥"
    finally:
        await clock.stop_registry_clock(app)
