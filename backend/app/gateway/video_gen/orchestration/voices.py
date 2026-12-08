"""Legacy voice dictionaries backed by the shared Doubao catalog, plus the merged view with channel voices.

- ``CURATED_VOICES``：4 条内置豆包音色的 legacy 字典（import 期快照，条数与键集合有测试钉着）。库里的 TTS 绑定
  **不并进来**，它们以「渠道音色」的身份进合并视图 ``list_voices()``。
- ``DOUBAO_TTS_ENABLED_SPEAKERS`` / ``DOUBAO_TTS_DEFAULT_SPEAKER`` 只按豆包 speaker id 过滤豆包那一段；渠道音色
  不受这两个 env 约束，可见性只由绑定的 ``visible_to_users`` 决定。
"""

from __future__ import annotations

import logging
import os

from app.gateway._shared.voice_catalog import CURATED_VOICES as _SHARED_CATALOG
from app.gateway._shared.voice_catalog import CatalogVoice

logger = logging.getLogger(__name__)


def _legacy_voice_dict(voice: CatalogVoice) -> dict[str, str]:
    return {
        "id": voice.id,
        "name": voice.name,
        "locale": voice.locale,
        "gender": "Male" if voice.gender == "male" else "Female",
        "provider": voice.provider,
    }


CURATED_VOICES: list[dict[str, str]] = [_legacy_voice_dict(voice) for voice in _SHARED_CATALOG]
LANG_LOCALE_MAP = {"zh": "zh-CN"}


def visible_doubao_voice_ids() -> list[str]:
    catalog_ids = {voice.id for voice in _SHARED_CATALOG}
    whitelist = [item.strip() for item in os.environ.get("DOUBAO_TTS_ENABLED_SPEAKERS", "").split(",") if item.strip()]
    if not whitelist:
        return [voice.id for voice in _SHARED_CATALOG]
    return [f"doubao:{speaker}" for speaker in whitelist if f"doubao:{speaker}" in catalog_ids]


def visible_channel_voices() -> list[dict[str, str]]:
    """名册里启用且上架（``visible_to_users``）的渠道音色，按绑定优先级；名册不取自库时为空。"""
    from app.gateway.model_config.tts_bridge import channel_voice_as_dict, channel_voice_targets

    return [channel_voice_as_dict(target) for target in channel_voice_targets() if target.visible_to_users]


def list_voices(*, doubao_ready: bool = True) -> list[dict[str, str]]:
    """用户可见音色的合并视图：内置豆包音色（按 env 白名单）+ 上架的渠道音色。

    五键 ``dict[str, str]``：``id`` / ``name`` / ``locale`` / ``gender`` / ``provider``。渠道音色的 ``provider`` 是它 id 的
    前缀（渠道的预设名），性别与语种取自绑定参数。``doubao_ready=False`` 表示调用方那边豆包客户端没配好（合成不了），
    这一段就不带。
    """
    static = [voice for voice in CURATED_VOICES if voice["id"] in set(visible_doubao_voice_ids())] if doubao_ready else []
    return [*static, *visible_channel_voices()]


def resolve_default_voice(lang: str, *, include_channel_voices: bool = False) -> str | None:
    """默认音色。

    豆包优先：env 指定的 speaker（须在可见目录内）→ 可见目录的第一条。豆包不可用（没配 ``VOLCENGINE_VOICE_ACCESS_KEY``）
    且带了 ``include_channel_voices`` 时，退到该语种下优先级最高的上架渠道音色；再没有就回到豆包目录的第一条（原行为）。
    ViMax 不带开关：它的旁白合成还不认渠道音色。
    """
    if lang not in LANG_LOCALE_MAP:
        return None
    allowed = visible_doubao_voice_ids()
    speaker = os.environ.get("DOUBAO_TTS_DEFAULT_SPEAKER", "").strip()
    candidate = f"doubao:{speaker}" if speaker else ""
    if candidate in allowed:
        return candidate
    if speaker:
        logger.warning("DOUBAO_TTS_DEFAULT_SPEAKER=%s 不在当前可用目录/白名单内，将使用目录默认音色", speaker)
    if allowed and os.environ.get("VOLCENGINE_VOICE_ACCESS_KEY"):
        return allowed[0]
    if include_channel_voices:
        locale = LANG_LOCALE_MAP[lang].lower()
        for voice in visible_channel_voices():
            if voice["locale"].lower().startswith(locale):
                return voice["id"]
    return allowed[0] if allowed else None
