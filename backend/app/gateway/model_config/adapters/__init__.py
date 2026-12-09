"""能力 adapter：协议族 × 预设 → 可调用的实现。登记处在 ``registry``，公共底座在 ``base``。

- ``search_360`` / ``fetch_360`` / ``asr_360`` / ``tts_360``：360 的四个协议族（批次 2）。
- ``search_deepseek`` / ``fetch_deepseek`` / ``ocr_deepseek`` / ``tts_deepseek`` / ``asr_deepseek``：DeepSeek 的五个
  协议族（批次 3），共用 ``deepseek_base`` 与本地媒体处理 ``media``。
- ``legacy``：本期不写新协议的既有实现——DuckDuckGo 搜索、Jina / InfoQuest 抓取、火山 openspeech TTS。
- ``probing``：把这些 adapter 当探针用（管理端「真实调用一次」）；随本包的 import 登记。
"""

from app.gateway.model_config.adapters import asr_360, asr_deepseek, fetch_360, fetch_deepseek, legacy, ocr_deepseek, probing, search_360, search_deepseek, tts_360, tts_deepseek  # noqa: F401  登记随 import 生效
from app.gateway.model_config.adapters.registry import ADAPTERS, Adapter, AdapterError, build, lookup, register

__all__ = ["ADAPTERS", "Adapter", "AdapterError", "build", "lookup", "register"]
