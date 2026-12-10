"""八种能力、协议族与预设的枚举，以及「能力 × 协议族」的参数 schema 与 JSON Schema 导出。

前端表单由这里的 JSON Schema 驱动（计划「每种能力 × 协议族一份 Pydantic schema，导出 JSON Schema
给前端渲染表单」）。可建绑定的组合 = ``COMBOS`` 里登记过的组合，未登记的组合写入口 422：adapter
分批落地（360 / DeepSeek / 豆包），哪一批落地就登记哪一批，避免管理员建出一条调用时才报
「无 adapter」的绑定。

协议族 = 线上形态，预设 = 厂商方言；二者与能力一起决定 adapter。同一把 360 key 的五种能力
协议族各不相同（对话 openai_chat / 搜索 json_search / …），所以「渠道 = 账号 + 端点 + 协议族」
意味着同一账号要接入几种协议族就建几个渠道，凭据各自引用同一个 env 名。

可建 ≠ 可用：组合决定管理员能不能建出绑定，``adapters`` 里的登记决定它运行时生不生效。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.gateway.model_config.errors import InvalidInput
from app.gateway.model_config.secrets import assert_no_secret_keys
from deerflow.config.model_config import ModeName

CAPABILITY_LLM = "llm"
CAPABILITY_IMAGE = "image"
CAPABILITY_VIDEO = "video"
CAPABILITY_TTS = "tts"
CAPABILITY_ASR = "asr"
CAPABILITY_OCR = "ocr"
CAPABILITY_SEARCH = "search"
CAPABILITY_FETCH = "fetch"

CAPABILITIES: tuple[str, ...] = (CAPABILITY_LLM, CAPABILITY_IMAGE, CAPABILITY_VIDEO, CAPABILITY_TTS, CAPABILITY_ASR, CAPABILITY_OCR, CAPABILITY_SEARCH, CAPABILITY_FETCH)

AUTH_STYLES: tuple[str, ...] = ("bearer", "raw", "header", "none")

#: 可以被「把渠道凭据导出为技能 env 名」引用的名字。前两个在宿主自动注入白名单里，第三个由
#: 技能自己的 required-secrets 通道消费（计划「密钥 · 技能通道」）。``ASR_360_BASE_URL`` 这类
#: 非密钥变量不在此列。
SKILL_EXPORT_ENV_NAMES: tuple[str, ...] = ("QIHU_API_KEY", "VOLCENGINE_VOICE_ACCESS_KEY", "ASR_360_API_KEY")

PROBE_STATUS_UNVERIFIED = "unverified"
PROBE_STATUS_PASS = "pass"
PROBE_STATUS_FAIL = "fail"
PROBE_STATUSES: tuple[str, ...] = (PROBE_STATUS_UNVERIFIED, PROBE_STATUS_PASS, PROBE_STATUS_FAIL)

CREDENTIAL_SOURCES: tuple[str, ...] = ("env", "encrypted")

# 生图 / 生视频「按名取用」的 provider 槽位，与 ``video_gen/providers/registry.py`` 的
# ``KNOWN_IMAGE_PROVIDERS`` / ``KNOWN_VIDEO_PROVIDERS`` 一一对应（tests 钉死）。
IMAGE_PROVIDER_SLOTS: tuple[str, ...] = ("seedream", "seedream-360", "gpt-image-2", "dashscope", "gpt-image-2.5-flare", "gpt-image-2.5-sunburst")
VIDEO_PROVIDER_SLOTS: tuple[str, ...] = ("seedance-ark", "seedance", "seedance-fast", "minimax-h3")


@dataclass(frozen=True)
class CapabilitySpec:
    name: str
    label: str
    # 热生效 = 改完即生效；False = 沿用启动快照，保存后标「待重启」
    hot: bool
    # 成本账本的媒体类型；LLM 走 model_pricing，不在此列
    media_type: str | None
    allows_system_default: bool
    notes: tuple[str, ...] = ()


CAPABILITY_SPECS: dict[str, CapabilitySpec] = {
    CAPABILITY_LLM: CapabilitySpec(CAPABILITY_LLM, "对话模型", True, None, True, ("名册注册名即绑定名；系统默认恒为 models[0]。",)),
    CAPABILITY_IMAGE: CapabilitySpec(CAPABILITY_IMAGE, "生图", False, "image", False, ("沿用启动快照：保存后需重启才生效。", "每个 provider 槽位只挂一个账号。")),
    CAPABILITY_VIDEO: CapabilitySpec(CAPABILITY_VIDEO, "生视频", False, "video", False, ("沿用启动快照：保存后需重启才生效。", "每个 provider 槽位只挂一个账号。")),
    CAPABILITY_TTS: CapabilitySpec(CAPABILITY_TTS, "语音合成", True, "tts", False, ("音色绑定渠道，不跨渠道降级。",)),
    CAPABILITY_ASR: CapabilitySpec(CAPABILITY_ASR, "语音识别", True, "asr", False, ()),
    CAPABILITY_OCR: CapabilitySpec(CAPABILITY_OCR, "文档识别", True, "ocr", False, ()),
    CAPABILITY_SEARCH: CapabilitySpec(CAPABILITY_SEARCH, "搜索", True, "search", False, ("同能力内按优先级最多尝试 2 条；429 / 5xx / 超时降级，4xx 不降级。",)),
    CAPABILITY_FETCH: CapabilitySpec(CAPABILITY_FETCH, "抓取", True, "fetch", False, ("同能力内按优先级最多尝试 2 条；429 / 5xx / 超时降级，4xx 不降级。",)),
}

RESTART_REQUIRED_CAPABILITIES: frozenset[str] = frozenset(name for name, spec in CAPABILITY_SPECS.items() if not spec.hot)
MEDIA_CAPABILITIES: frozenset[str] = frozenset(name for name, spec in CAPABILITY_SPECS.items() if spec.media_type is not None)

#: 工具类能力在成本账本里的 ``method``（媒体类型由 ``media_constants.METHOD_TO_MEDIA_TYPE`` 反查）。分发层
#: （搜索 / 抓取 / 识别 / 文档识别）、语音合成、探活估花费共用这一份。合成不走 ``dispatch.run``（音色属于
#: 渠道，不跨渠道降级），但账本与价目按同一个 method 认。
CAPABILITY_COST_METHODS: dict[str, str] = {
    CAPABILITY_TTS: "synthesize_sse",
    CAPABILITY_SEARCH: "web_search",
    CAPABILITY_FETCH: "web_fetch",
    CAPABILITY_ASR: "transcribe",
    CAPABILITY_OCR: "recognize",
}


@dataclass(frozen=True)
class ProtocolFamily:
    name: str
    label: str
    capabilities: tuple[str, ...]
    notes: tuple[str, ...] = ()


OPENAI_CHAT = "openai_chat"
ARK_ASYNC_TASK = "ark_async_task"
QIHU_UNIFIED = "qihu_unified"
OPENAI_COMPATIBLE_IMAGE = "openai_compatible_image"
SSE_TTS = "sse_tts"
STREAM_TTS = "stream_tts"
OPENSPEECH_TTS = "openspeech_tts"
JSON_ASR = "json_asr"
MULTIPART_ASR = "multipart_asr"
WS_ASR = "ws_asr"
MULTIPART_OCR = "multipart_ocr"
JSON_SEARCH = "json_search"
JSON_FETCH = "json_fetch"
READER_FETCH = "reader_fetch"
CHAT_BROWSER = "chat_browser"
DDG_SEARCH = "ddg_search"

#: 能力表里声明、adapter 按 ``COMBOS`` 登记的协议族。``available`` 由 ``COMBOS`` 推导。
PROTOCOL_FAMILIES: dict[str, ProtocolFamily] = {
    OPENAI_CHAT: ProtocolFamily(OPENAI_CHAT, "OpenAI 兼容对话", (CAPABILITY_LLM,), ("覆盖 360 / Ark / DeepSeek / 任意 OpenAI 兼容网关。",)),
    ARK_ASYNC_TASK: ProtocolFamily(ARK_ASYNC_TASK, "方舟异步任务", (CAPABILITY_IMAGE, CAPABILITY_VIDEO)),
    QIHU_UNIFIED: ProtocolFamily(QIHU_UNIFIED, "360 统一网关", (CAPABILITY_IMAGE, CAPABILITY_VIDEO)),
    OPENAI_COMPATIBLE_IMAGE: ProtocolFamily(OPENAI_COMPATIBLE_IMAGE, "OpenAI 兼容生图", (CAPABILITY_IMAGE,)),
    SSE_TTS: ProtocolFamily(SSE_TTS, "SSE 流式 TTS", (CAPABILITY_TTS,)),
    STREAM_TTS: ProtocolFamily(STREAM_TTS, "流式音频 TTS", (CAPABILITY_TTS,), ("音频以原始字节流返回（HTTP / WebSocket），不是 SSE。",)),
    OPENSPEECH_TTS: ProtocolFamily(OPENSPEECH_TTS, "火山 openspeech TTS", (CAPABILITY_TTS,), ("沿用现有 voice_twin/volcengine_client.py，本计划不写新 adapter。",)),
    JSON_ASR: ProtocolFamily(JSON_ASR, "JSON 语音识别", (CAPABILITY_ASR,)),
    MULTIPART_ASR: ProtocolFamily(MULTIPART_ASR, "multipart 语音识别", (CAPABILITY_ASR,)),
    WS_ASR: ProtocolFamily(WS_ASR, "WebSocket realtime 语音识别", (CAPABILITY_ASR,)),
    MULTIPART_OCR: ProtocolFamily(MULTIPART_OCR, "multipart 文档识别", (CAPABILITY_OCR,)),
    JSON_SEARCH: ProtocolFamily(JSON_SEARCH, "JSON 搜索", (CAPABILITY_SEARCH,)),
    JSON_FETCH: ProtocolFamily(JSON_FETCH, "JSON 抓取", (CAPABILITY_FETCH,)),
    READER_FETCH: ProtocolFamily(READER_FETCH, "Reader 抓取", (CAPABILITY_FETCH,), ("沿用 tools 段的 Jina / InfoQuest 实现，本计划不写新 adapter。",)),
    CHAT_BROWSER: ProtocolFamily(CHAT_BROWSER, "对话式浏览", (CAPABILITY_FETCH,), ("有损，默认最低优先级。",)),
    DDG_SEARCH: ProtocolFamily(DDG_SEARCH, "DuckDuckGo 搜索", (CAPABILITY_SEARCH,), ("无密钥，沿用 tools 段的既有实现。",)),
}


@dataclass(frozen=True)
class Preset:
    name: str
    label: str
    default_base_url: str | None
    auth_style: str
    suggested_env_var: str | None = None
    suggested_use: str | None = None
    #: 这个预设能挂在哪些协议族上。有「任意预设」组合的协议族（如 openai_chat）在表单里照样
    #: 提供这些预设——它们只贡献默认端点 / 建议 env 名，不参与该族的能力校验。
    families: tuple[str, ...] = ()


PRESETS: dict[str, Preset] = {
    "qihu": Preset("qihu", "360", "https://api.360.cn/v1", "bearer", "QIHU_API_KEY", "deerflow.models.patched_openai:PatchedChatOpenAI", (OPENAI_CHAT, QIHU_UNIFIED, SSE_TTS, JSON_ASR, JSON_SEARCH, CHAT_BROWSER)),
    "deepseek": Preset(
        "deepseek", "DeepSeek", "https://api.deepseek.com", "bearer", "DEEPSEEK_API_KEY", "deerflow.models.patched_deepseek:PatchedChatDeepSeek", (OPENAI_CHAT, JSON_SEARCH, JSON_FETCH, MULTIPART_OCR, MULTIPART_ASR, STREAM_TTS)
    ),
    "ark": Preset("ark", "火山方舟", "https://ark.cn-beijing.volces.com/api/v3", "bearer", "ARK_API_KEY", "deerflow.models.patched_openai:PatchedChatOpenAI", (OPENAI_CHAT, ARK_ASYNC_TASK)),
    # 语音控制台的一把 API Key（握手头 X-Api-Key）：语音合成与实时语音识别都认它
    "volcengine": Preset("volcengine", "火山引擎 openspeech", "https://openspeech.bytedance.com", "raw", "VOLCENGINE_VOICE_ACCESS_KEY", None, (OPENSPEECH_TTS, WS_ASR)),
    # 豆包的联网搜索是另一个控制台、另一把 Key（Bearer），与语音那把不通用
    "volcengine_search": Preset("volcengine_search", "火山引擎联网搜索（豆包搜索）", "https://open.feedcoopapi.com", "bearer", "VOLCENGINE_SEARCH_API_KEY", None, (JSON_SEARCH, JSON_FETCH)),
    "jina": Preset("jina", "Jina Reader", "https://r.jina.ai", "bearer", "JINA_API_KEY", None, (READER_FETCH,)),
    "infoquest": Preset("infoquest", "InfoQuest", None, "bearer", "INFOQUEST_API_KEY", None, (READER_FETCH,)),
    "ddg": Preset("ddg", "DuckDuckGo", None, "none", None, None, (DDG_SEARCH,)),
    "openai_compatible": Preset("openai_compatible", "OpenAI 兼容网关", None, "bearer", None, "deerflow.models.patched_openai:PatchedChatOpenAI", (OPENAI_CHAT, OPENAI_COMPATIBLE_IMAGE)),
}


# ── 参数 schema ──────────────────────────────────────────────────────────────


class ParamsModel(BaseModel):
    """参数基类：允许自由扩展（provider 专属参数各不相同），但不允许出现密钥字段。"""

    model_config = ConfigDict(extra="allow")

    @model_validator(mode="after")
    def _reject_secret_keys(self) -> ParamsModel:
        assert_no_secret_keys(self.model_dump(), what="绑定参数")
        return self


class LLMParams(ParamsModel):
    """LLM 绑定的「高级参数」：即 yaml 条目里除 name / model / api_key / base_url 之外的全部字段。

    ``use`` 是模型类路径；``modes`` 是用户可选模式（LLM 的可见性沿用 ``modes: []``）；
    其余未声明的键原样透传给 provider（temperature / max_tokens / extra_body …）。
    """

    use: str = Field(default="deerflow.models.patched_openai:PatchedChatOpenAI", description="模型类路径（provider 类）", min_length=1)
    display_name: str | None = Field(default=None, description="用户侧显示名", max_length=64)
    description: str | None = Field(default=None, description="模型说明", max_length=512)
    modes: list[ModeName] = Field(default_factory=list, description="用户可选模式；留空 = 不对用户可见")
    supports_vision: bool = Field(default=False, description="是否支持图片输入")
    supports_thinking: bool = Field(default=False, description="是否支持思考模式")
    supports_reasoning_effort: bool = Field(default=False, description="是否支持 reasoning_effort")
    reasoning_effort_none_with_tools: bool = Field(default=False, description="带工具的请求强制 reasoning_effort=none")
    when_thinking_enabled: dict | None = Field(default=None, description="思考模式开启时的额外设置")
    when_thinking_disabled: dict | None = Field(default=None, description="思考模式关闭时的额外设置")
    thinking: dict | None = Field(default=None, description="思考设置（when_thinking_enabled 的简写）")
    use_responses_api: bool | None = Field(default=None, description="是否走 /v1/responses")
    output_version: str | None = Field(default=None, description="结构化输出版本，如 responses/v1")
    pricing: dict | None = Field(default=None, description="启动兜底定价（控制台 model_pricing 表优先）")
    base_url: str | None = Field(default=None, description="覆盖渠道默认端点；留空用渠道的", max_length=255)

    @model_validator(mode="after")
    def _reject_column_fields(self) -> LLMParams:
        for reserved in ("name", "model", "api_key"):
            if reserved in self.model_extra:
                raise InvalidInput("reserved_param", f"字段 {reserved!r} 是绑定的列，不能写在高级参数里。")
        return self


class ImageProviderParams(ParamsModel):
    """生图绑定：``provider`` 是「按名取用」的槽位名，``upstream_model`` 覆盖该槽位的模型 id。"""

    provider: Literal["seedream", "seedream-360", "gpt-image-2", "dashscope", "gpt-image-2.5-flare", "gpt-image-2.5-sunburst"] = Field(description="provider 槽位（映射现有 provider 类，不新增类）")


class VideoProviderParams(ParamsModel):
    """生视频绑定：``provider`` 是「按名取用」的槽位名，``upstream_model`` 覆盖该槽位的模型 id。"""

    provider: Literal["seedance-ark", "seedance", "seedance-fast", "minimax-h3"] = Field(description="provider 槽位（映射现有 provider 类，不新增类）")
    resolution: str | None = Field(default=None, description="分辨率；留空用 provider 默认", max_length=16)


#: TTS 绑定并发档位的硬上限：两个 TTS 参数模型与 ``tts_bridge`` 的钳位共用这一个数，
#: 免得表单能填的上限和运行时真正生效的上限各走各的。
MAX_TTS_CONCURRENCY = 10
#: 并发档位的说明（两个 TTS 参数模型共用）：表单里就是这一行的提示，管理员调高之前该看到后果。
_TTS_CONCURRENCY_DESCRIPTION = "该渠道的并发上限（1–10）；留空用 3。高过上游限流档位会持续 429，而音色属于渠道、不换第二条绑定，配音会直接失败——只在确认上游档位够宽时调高"


class TTSVoiceParams(ParamsModel):
    """TTS 绑定 = 一个音色：``upstream_model`` 是该渠道的音色 id，这里是音色的属性。

    ``speed_ratio`` 只是展示属性（任务上的语速才是生效的那个）。``model`` 是合成模型——音色是挂在
    模型下面的，绑定的上游模型位给了音色，模型只能放这里；留空用该预设的默认模型。
    ``concurrency`` 是这条渠道的并发上限（限流档位）：付费云 TTS 默认按 3 并发，渠道限流更严时往下调；
    上游档位更宽时可以往上调到 ``MAX_TTS_CONCURRENCY``，调高时 ``tts_bridge`` 会告警一条。
    """

    locale: str = Field(default="zh-CN", description="语种区域", max_length=16)
    gender: Literal["male", "female"] = Field(description="性别")
    speed_ratio: float = Field(default=1.0, ge=0.5, le=2.0, description="语速倍率")
    model: str | None = Field(default=None, description="合成模型 id（如 volcengine/seed-tts-2.0）；留空用该预设的默认模型", max_length=128)
    concurrency: int | None = Field(default=None, ge=1, le=MAX_TTS_CONCURRENCY, description=_TTS_CONCURRENCY_DESCRIPTION)


class FreeParams(ParamsModel):
    """无固定参数形态的能力：其余键由 adapter 自行解释。"""


class Search360Params(ParamsModel):
    """360 智搜的输出控制。接口档位（``ref_prom``，如 ``aiso-pro``）写在绑定的上游模型上——档位不同价不同，
    写在那里才能按档位建模型级的价、同一账号的不同档位各建一条绑定。"""

    count: int = Field(default=5, ge=1, le=20, description="返回条数上限（官方上限 20）")
    summary_len: int | None = Field(default=None, ge=120, le=3000, description="AI 摘要长度倾向值（aiso 系列有效）")
    fresh_day: int | None = Field(default=None, ge=0, le=3650, description="只检索最近多少天")
    date_range: str | None = Field(default=None, description="时间范围，如 2025-01-01,2025-01-30", max_length=64)


class BrowserFetchParams(ParamsModel):
    """360 网页分析：``upstream_model`` 是用来读网页的对话模型（如 ``360gpt-pro``），没有别的可调参数。"""


class SearchDeepSeekParams(ParamsModel):
    """DeepSeek 网页搜索的输出控制。这项工具没有模型档位，``upstream_model`` 只是显示标签。"""

    count: int = Field(default=5, ge=1, le=50, description="返回条数上限（官方上限 50）")
    need_content: bool = Field(default=False, description="同时返回页面正文；默认只给摘要（正文更长，更占模型上下文）")


class OcrDeepSeekParams(ParamsModel):
    """DeepSeek 文档识别：只有识别模式一个参数。没有模型档位，``upstream_model`` 只是显示标签。"""

    purpose: Literal["text_recognition", "rich_layout_recognition"] = Field(default="text_recognition", description="纯文字提取（text_recognition）/ 带版面（rich_layout_recognition：所有文件逐页识别，更慢）")


class TTSDeepSeekVoiceParams(ParamsModel):
    """DeepSeek 语音合成 = 一个音色：``upstream_model`` 是音色 id（``stella`` / ``tide``）。

    这条上游没有语速参数，也没有合成模型可选，所以不像 ``TTSVoiceParams`` 那样带 ``speed_ratio`` / ``model``。
    ``concurrency`` 是这条渠道的并发上限（官方每账号 50 并发，付费云 TTS 仍按 3 起步，上限 ``MAX_TTS_CONCURRENCY``）。
    """

    locale: str = Field(default="zh-CN", description="语种区域", max_length=16)
    gender: Literal["male", "female"] = Field(description="性别")
    concurrency: int | None = Field(default=None, ge=1, le=MAX_TTS_CONCURRENCY, description=_TTS_CONCURRENCY_DESCRIPTION)
    transport: Literal["rest", "ws"] = Field(default="rest", description="HTTP 流式（rest，默认）/ WebSocket（ws：有显式的结束事件；经代理出网时流式响应被掐断的话换它）")


#: 站点过滤里最多几个站点（上游限制）
MAX_SITES = 20
_SITES_SPLIT = re.compile(r"[,，\s]+")


def split_sites(value: str | None) -> tuple[str, ...]:
    """绑定参数 ``sites``（逗号 / 空白分隔的一个字符串——控制台表单渲染不了字符串数组）→ 去掉空白项的元组。"""
    return tuple(site for site in _SITES_SPLIT.split(value if isinstance(value, str) else "") if site)


class SearchVolcengineParams(ParamsModel):
    """豆包网页搜索的输出控制。这项工具没有模型档位，``upstream_model`` 只是显示标签。"""

    count: int = Field(default=5, ge=1, le=50, description="返回条数上限（官方上限 50）；与调用方要的条数取小")
    need_content: bool = Field(default=False, description="只返回带正文的条目；默认不限制")
    content_format: Literal["text", "markdown"] | None = Field(default=None, description="页面正文的格式；选了之后条目内容优先取正文，上游没给正文时仍用摘要")
    sites: str | None = Field(default=None, description="只搜这些站点，填完整域名（如 example.com），多个用逗号隔开（最多 20 个）", max_length=1024)
    query_rewrite: bool = Field(default=False, description="让上游改写搜索词再搜（会增加耗时）")

    @field_validator("sites")
    @classmethod
    def _sites_are_bounded(cls, value: str | None) -> str | None:
        if value is not None:
            sites = split_sites(value)
            if not sites:
                raise InvalidInput("invalid_params", "站点过滤不能只填分隔符。")
            if len(sites) > MAX_SITES:
                raise InvalidInput("invalid_params", f"站点过滤最多 {MAX_SITES} 个。")
        return value


class ASRVolcengineParams(ParamsModel):
    """豆包实时语音识别的会话参数。模型固定 ``seed-asr-realtime-2.0``，``upstream_model`` 只是显示标签。"""

    send_mode: Literal["realtime", "fast"] = Field(default="realtime", description="发包节奏：realtime 按音频时钟发（官方示例的做法，一段录音要等满全长，上限 15 分钟）；fast 连发（上限 60 分钟，是否被完整处理没有实测过）")
    delay: Literal["low", "medium", "high"] = Field(default="high", description="识别延迟档：low 出结果最快，high 最准")
    show_words_timestamps: bool = Field(default=False, description="要上游的字词时间戳（没有实测过；上游没给时仍只有句级）")
    silence_duration_ms: int = Field(default=800, ge=100, le=5000, description="判定一句话结束的静音时长（毫秒）")


@dataclass(frozen=True)
class Combo:
    capability: str
    protocol_family: str
    # None = 任意预设
    preset: str | None
    label: str
    params_model: type[ParamsModel]
    notes: tuple[str, ...] = ()
    restart_required: bool = False
    # 成本账本的 provider 键；None = 取 params.provider（provider 槽位名）或按预设推导
    pricing_provider: str | None = None
    # 不进成本账本的实现（无密钥的免费搜索 / 抓取）：没有价可查，不算「未定价」，分发时也不写账本行
    unmetered: bool = False
    # 这类工具没有「模型」要发给上游，``upstream_model`` 只是显示标签：可以带空白，也不按模型 id 查价
    model_is_label: bool = False


#: 已登记的可建组合：五个批次都落了地，再新增协议族时 adapter 与组合一起登记。
COMBOS: tuple[Combo, ...] = (
    Combo(CAPABILITY_LLM, OPENAI_CHAT, None, "OpenAI 兼容对话", LLMParams),
    Combo(CAPABILITY_IMAGE, ARK_ASYNC_TASK, "ark", "方舟生图", ImageProviderParams, restart_required=True),
    Combo(CAPABILITY_IMAGE, QIHU_UNIFIED, "qihu", "360 生图", ImageProviderParams, restart_required=True),
    Combo(CAPABILITY_IMAGE, OPENAI_COMPATIBLE_IMAGE, None, "OpenAI 兼容生图", ImageProviderParams, restart_required=True),
    Combo(CAPABILITY_VIDEO, ARK_ASYNC_TASK, "ark", "方舟生视频", VideoProviderParams, restart_required=True),
    Combo(CAPABILITY_VIDEO, QIHU_UNIFIED, "qihu", "360 生视频", VideoProviderParams, restart_required=True),
    Combo(CAPABILITY_TTS, OPENSPEECH_TTS, "volcengine", "火山 openspeech TTS", TTSVoiceParams, ("上游模型填火山语音控制台里的音色 id（speaker）。",), pricing_provider="doubao_tts"),
    Combo(CAPABILITY_TTS, SSE_TTS, "qihu", "360 语音合成", TTSVoiceParams, ("上游模型填音色 id（如 zh_female_vv_uranus_bigtts）。",), pricing_provider="qihu_tts"),
    Combo(CAPABILITY_ASR, JSON_ASR, "qihu", "360 语音识别", FreeParams, ("上游模型填识别模型 id（如 volcengine/asr-turbo）。",), pricing_provider="qihu_asr"),
    Combo(CAPABILITY_SEARCH, DDG_SEARCH, "ddg", "DuckDuckGo 搜索", FreeParams, unmetered=True, model_is_label=True),
    Combo(CAPABILITY_SEARCH, JSON_SEARCH, "qihu", "360 智搜", Search360Params, ("按接口档位计费：上游模型填该账号开通的档位（如 aiso-pro）。",), pricing_provider="qihu_search"),
    Combo(CAPABILITY_FETCH, READER_FETCH, None, "Reader 抓取", FreeParams, unmetered=True, model_is_label=True),
    Combo(
        CAPABILITY_FETCH,
        CHAT_BROWSER,
        "qihu",
        "360 网页分析（有损）",
        BrowserFetchParams,
        ("有损：只抓静态页面，需要动态加载的页面效果差；新建的绑定排在能力内最后，只在 Reader 抓取之后才轮到它。", "上游模型填用来读网页的对话模型 id（如 360gpt-pro）。"),
        pricing_provider="qihu_fetch",
    ),
    Combo(CAPABILITY_SEARCH, JSON_SEARCH, "deepseek", "DeepSeek 网页搜索", SearchDeepSeekParams, ("按次计费。上游模型一栏只是这条绑定的显示名，不参与调用。",), pricing_provider="deepseek_search", model_is_label=True),
    Combo(
        CAPABILITY_FETCH, JSON_FETCH, "deepseek", "DeepSeek 网页抓取", FreeParams, ("按次计费，返回页面的 Markdown 正文；拿不到正文的页面交给下一条绑定再抓。上游模型一栏只是显示名。",), pricing_provider="deepseek_fetch", model_is_label=True
    ),
    Combo(
        CAPABILITY_OCR, MULTIPART_OCR, "deepseek", "DeepSeek 文档识别", OcrDeepSeekParams, ("按页计费，上游只对成功识别的页计费。支持 PDF / Word / PPT / 图片。上游模型一栏只是显示名。",), pricing_provider="deepseek_ocr", model_is_label=True
    ),
    Combo(
        CAPABILITY_TTS,
        STREAM_TTS,
        "deepseek",
        "DeepSeek 语音合成",
        TTSDeepSeekVoiceParams,
        ("音色只有 stella（女声）与 tide（男声）：上游模型填其中一个。", "没有语速参数：任务上的语速对它不生效。", "不返回时间戳：用它配音的片段没有字级字幕，字幕回落到句级。", "只出 wav：要 mp3 时在网关里转码。"),
        pricing_provider="deepseek_tts",
    ),
    Combo(
        CAPABILITY_ASR,
        MULTIPART_ASR,
        "deepseek",
        "DeepSeek 语音识别",
        FreeParams,
        ("整段上传：单段最长 120 秒、最大 8 MiB，超长录音请先切段。", "不返回时间戳：只有整段文字，没有分句。", "mp3 / 视频这类文件会先在网关里转成 WAV 再上传。", "上游模型一栏只是显示名。"),
        pricing_provider="deepseek_asr",
        model_is_label=True,
    ),
    Combo(
        CAPABILITY_SEARCH,
        JSON_SEARCH,
        "volcengine_search",
        "豆包网页搜索",
        SearchVolcengineParams,
        ("按次计费，用的是豆包搜索控制台的 Key（与语音那把不通用）。", "搜索词最多 100 个字符：超了的交给下一条绑定。", "上游模型一栏只是显示名。"),
        pricing_provider="doubao_search",
        model_is_label=True,
    ),
    Combo(
        CAPABILITY_FETCH,
        JSON_FETCH,
        "volcengine_search",
        "豆包网页解析",
        FreeParams,
        ("按次计费，返回页面的纯文本正文；不执行 JavaScript，要动态加载的页面读不到正文，交给下一条绑定再抓。", "必须是「按量后付费」的 Key：订阅套餐的 Key 调不了这个接口。", "上游模型一栏只是显示名。"),
        pricing_provider="doubao_fetch",
        model_is_label=True,
    ),
    Combo(
        CAPABILITY_ASR,
        WS_ASR,
        "volcengine",
        "豆包实时语音识别",
        ASRVolcengineParams,
        ("按音频时长计费。", "默认按音频时钟发包：识别一段录音要等满它的全长，超过 15 分钟的录音交给下一条绑定。", "时间戳默认按句；字级时间戳要打开绑定参数，且没有实测过。", "上游模型一栏只是显示名。"),
        pricing_provider="doubao_asr",
        model_is_label=True,
    ),
)


def find_combo(capability: str, protocol_family: str, preset: str | None) -> Combo | None:
    for combo in COMBOS:
        if combo.capability == capability and combo.protocol_family == protocol_family and (combo.preset is None or combo.preset == preset):
            return combo
    return None


def available_protocol_families() -> dict[str, set[str]]:
    """协议族 → 当前可建的能力集合。"""
    out: dict[str, set[str]] = {}
    for combo in COMBOS:
        out.setdefault(combo.protocol_family, set()).add(combo.capability)
    return out


def validate_channel_shape(protocol_family: str, preset: str | None) -> None:
    """渠道的协议族 × 预设必须至少支撑一个已登记的组合。"""
    if protocol_family not in PROTOCOL_FAMILIES:
        raise InvalidInput("unknown_protocol_family", f"未知协议族 {protocol_family!r}。", details={"protocol_families": sorted(PROTOCOL_FAMILIES)})
    if preset is not None and preset not in PRESETS:
        raise InvalidInput("unknown_preset", f"未知预设 {preset!r}。", details={"presets": sorted(PRESETS)})
    if not any(combo.protocol_family == protocol_family and (combo.preset is None or combo.preset == preset) for combo in COMBOS):
        raise InvalidInput("no_capability_for_channel", f"协议族 {protocol_family!r} × 预设 {preset!r} 下没有可用的能力组合。")


def validate_params(capability: str, protocol_family: str, preset: str | None, params: dict | None) -> dict:
    """按「能力 × 协议族」的 schema 校验参数，返回落库的 dict（空 → {}）。"""
    combo = find_combo(capability, protocol_family, preset)
    if combo is None:
        raise InvalidInput("unknown_combo", "该能力 × 协议族 × 预设的组合尚未接入。", details={"capability": capability, "protocol_family": protocol_family, "preset": preset})
    try:
        parsed = combo.params_model.model_validate(params or {})
    except Exception as exc:  # pydantic ValidationError 或我们自己的 InvalidInput
        if isinstance(exc, InvalidInput):
            raise
        from app.gateway.model_config.secrets import redact_error

        raise InvalidInput("invalid_params", "绑定参数不合法。", details={"errors": redact_error(exc)}) from exc
    return parsed.model_dump(mode="json", exclude_unset=True)


def combo_pricing_provider(capability: str, protocol_family: str | None, preset: str | None) -> tuple[str | None, bool]:
    """组合自带的 (成本账本 provider 键, 是否不进账本)。组合查不到时是 ``(None, False)``。"""
    combo = find_combo(capability, protocol_family, preset) if protocol_family is not None else None
    if combo is None:
        return None, False
    return combo.pricing_provider, combo.unmetered


def default_pricing_provider(capability: str, params: dict | None, *, protocol_family: str | None = None, preset: str | None = None) -> str | None:
    """媒体绑定在成本账本里的 provider 键（与 ``media_pricing.provider`` 对齐）。

    工具类能力（TTS / ASR / 搜索 / 抓取）由组合带出来；生图 / 生视频取 ``params.provider`` 槽位名，
    ``seedance-fast`` 与 ``seedance`` 同价目。不带协议族的调用沿用批次 1a 的口径（只认得生图 / 生视频
    与火山的 TTS）。``PROVIDER_MODEL_ALIASES`` 是代码契约，这里不扩张它——查不到价就显式 unpriced。
    """
    params = params or {}
    if protocol_family is not None:
        provider, _ = combo_pricing_provider(capability, protocol_family, preset)
        if provider is not None:
            return provider
    if capability == CAPABILITY_IMAGE:
        return params.get("provider")
    if capability == CAPABILITY_VIDEO:
        provider = params.get("provider")
        return "seedance" if provider == "seedance-fast" else provider
    if capability == CAPABILITY_TTS:
        return "doubao_tts"
    return None


def form_schemas() -> dict[str, Any]:
    """导出给前端渲染表单的全部枚举与 JSON Schema。"""
    available = available_protocol_families()
    families = []
    for family in PROTOCOL_FAMILIES.values():
        caps = sorted(available.get(family.name, ()))
        own = [combo for combo in COMBOS if combo.protocol_family == family.name]
        any_preset = any(combo.preset is None for combo in own)
        presets = {combo.preset for combo in own if combo.preset}
        if any_preset:
            presets |= {preset.name for preset in PRESETS.values() if family.name in preset.families}
        families.append(
            {
                "name": family.name,
                "label": family.label,
                "notes": list(family.notes),
                "capabilities": caps,
                "available": bool(caps),
                # 该协议族下可选的预设，以及「不限预设」是否合法（由是否有任意预设的组合决定）
                "presets": sorted(presets),
                "any_preset": any_preset,
            }
        )
    combos = []
    for combo in COMBOS:
        schema = combo.params_model.model_json_schema()
        combos.append(
            {
                "capability": combo.capability,
                "protocol_family": combo.protocol_family,
                "preset": combo.preset,
                "label": combo.label,
                "notes": list(combo.notes),
                "restart_required": combo.restart_required,
                # 「模型」一栏只是显示名（可以带空白）还是发给上游的真实 id；不进成本账本（测试不弹费用确认）
                "model_is_label": combo.model_is_label,
                "unmetered": combo.unmetered,
                "params_schema": schema,
                "declared_fields": sorted(combo.params_model.model_fields),
            }
        )
    return {
        "capabilities": [{"name": spec.name, "label": spec.label, "hot": spec.hot, "media_type": spec.media_type, "allows_system_default": spec.allows_system_default, "notes": list(spec.notes)} for spec in CAPABILITY_SPECS.values()],
        "protocol_families": families,
        "presets": [
            {
                "name": preset.name,
                "label": preset.label,
                "default_base_url": preset.default_base_url,
                "auth_style": preset.auth_style,
                "suggested_env_var": preset.suggested_env_var,
                "suggested_use": preset.suggested_use,
                "families": list(preset.families),
            }
            for preset in PRESETS.values()
        ],
        "combos": combos,
        "auth_styles": list(AUTH_STYLES),
        "probe_statuses": list(PROBE_STATUSES),
        "credential_sources": list(CREDENTIAL_SOURCES),
        "skill_export_env_names": list(SKILL_EXPORT_ENV_NAMES),
    }


@dataclass(frozen=True)
class SkillExports:
    """渠道 ``extra_json.skill_env_exports`` 的形状：只能是白名单里的名字。"""

    names: tuple[str, ...] = field(default_factory=tuple)

    @classmethod
    def parse(cls, extra_json: dict | None) -> SkillExports:
        raw = (extra_json or {}).get("skill_env_exports", [])
        if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
            raise InvalidInput("invalid_skill_env_exports", "skill_env_exports 必须是环境变量名数组。")
        unknown = sorted(set(raw) - set(SKILL_EXPORT_ENV_NAMES))
        if unknown:
            raise InvalidInput("unknown_skill_env_export", "只能导出为技能认得的 env 名。", details={"unknown": unknown, "allowed": list(SKILL_EXPORT_ENV_NAMES)})
        return cls(tuple(dict.fromkeys(raw)))


def as_json(value: Any) -> Any:
    """JSON 列的纯 Python 形态（pydantic → dict）。"""
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return value
