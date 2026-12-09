"""能力 adapter：协议族 × 预设 → 可调用的实现。登记处在 ``registry``，公共底座在 ``base``。

- ``search_360`` / ``fetch_360`` / ``asr_360`` / ``tts_360``：360 的四个协议族（批次 2）。
- ``search_deepseek`` / ``fetch_deepseek`` / ``ocr_deepseek`` / ``tts_deepseek`` / ``asr_deepseek``：DeepSeek 的五个
  协议族（批次 3），共用 ``deepseek_base`` 与本地媒体处理 ``media``。
- ``search_volcengine`` / ``fetch_volcengine``：豆包的网页搜索与网页解析（批次 4），共用 ``volcengine_base``。
- ``asr_volcengine``：豆包的实时语音识别（WebSocket，批次 4）；WebSocket 传输共用的一小段在 ``ws``。
- ``legacy``：本期不写新协议的既有实现——DuckDuckGo 搜索、Jina / InfoQuest 抓取、火山 openspeech TTS。
- ``probing``：把这些 adapter 当探针用（管理端「真实调用一次」）；随本包的 import 登记。
"""

from app.gateway.model_config.adapters import (  # noqa: F401  登记随 import 生效
    asr_360,
    asr_deepseek,
    asr_volcengine,
    fetch_360,
    fetch_deepseek,
    fetch_volcengine,
    legacy,
    ocr_deepseek,
    probing,
    search_360,
    search_deepseek,
    search_volcengine,
    tts_360,
    tts_deepseek,
)
from app.gateway.model_config.adapters.registry import ADAPTERS, Adapter, AdapterError, build, lookup, register

__all__ = ["ADAPTERS", "Adapter", "AdapterError", "build", "lookup", "register"]
