"""能力 adapter：协议族 × 预设 → 可调用的实现。登记处在 ``registry``，公共底座在 ``base``。

- ``search_360`` / ``fetch_360`` / ``asr_360`` / ``tts_360``：360 的四个协议族（批次 2）。
- ``legacy``：本期不写新协议的既有实现——DuckDuckGo 搜索、Jina / InfoQuest 抓取、火山 openspeech TTS。
"""

from app.gateway.model_config.adapters import asr_360, fetch_360, legacy, search_360, tts_360  # noqa: F401  登记随 import 生效
from app.gateway.model_config.adapters.registry import ADAPTERS, Adapter, AdapterError, build, lookup, register

__all__ = ["ADAPTERS", "Adapter", "AdapterError", "build", "lookup", "register"]
