"""探针：用渠道自己的凭据打一次上游，确认「连通 / 鉴权」，或最小地真调一次。

两档：

- ``connect``：只打一个不出钱的只读端点（对话 = ``GET /models``）；
- ``generate``：发一次最小的计费请求（对话 = 1 个 output token），按 ``model_pricing`` 估一笔花费。

结论落绑定的 ``probe_status`` 与审计表（``store.record_probe``），**不写** ``external_api_calls``。

每个协议族注册一个 prober（``PROBERS``）；adapter 分批落地，哪一批落地就注册哪一批。没注册的协议族
显式回 ``probe_unsupported``——**不做**「随便 GET 一下 base_url」的通用兜底：不同网关对裸路径的响应
形态各异，一个 404 既可能是密钥错也可能是路径不存在，探出红灯会比不探更误导管理员。

搜索 / 抓取 / 识别 / 合成这几个协议没有「不出钱的只读端点」：它们的探针（``adapters/probing.py``）只有
「真实调用」一档，发一次最小的请求；``connect`` 档与渠道级探活在这里显式拒绝。

错误信息里可能回显鉴权头（有些网关把收到的 token 原样写进 4xx 的 body），所以落库与回响应前都过
``scrub`` + 把 ``Bearer …`` / ``Authorization`` 形态的片段掩掉。
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any

import httpx

from app.gateway.model_config.errors import InvalidInput, ModelConfigError
from app.gateway.model_config.schemas import OPENAI_CHAT
from app.gateway.model_config.secrets import scrub
from app.gateway.model_config.store import ResolvedSecret

logger = logging.getLogger(__name__)

TIER_CONNECT = "connect"
TIER_GENERATE = "generate"
TIERS: tuple[str, ...] = (TIER_CONNECT, TIER_GENERATE)

CONNECT_TIMEOUT_SECONDS = 10.0
GENERATE_TIMEOUT_SECONDS = 30.0

#: 模型列表接口一次最多回多少个 id（上游可能回上千个；超出时截断并标 ``truncated``）
MODELS_LIST_LIMIT = 500

#: 上游响应体进错误信息前的截断长度
_EXCERPT = 200
_TOKEN_SHAPE = re.compile(r"(?i)\b(bearer)\s+[\w.\-+=/]+")

_transport: httpx.AsyncBaseTransport | None = None  # 测试注入 MockTransport；生产为 None（真实网络）


@dataclass(frozen=True)
class ProbeOutcome:
    ok: bool
    http_status: int | None
    duration_ms: int
    endpoint: str | None = None
    error: str | None = None
    estimated_cost: float | None = None
    #: 估出 ``estimated_cost`` 所用的价目币种（跟着价目行走）；没估出花费就是 None
    estimated_cost_currency: str | None = None


@dataclass(frozen=True)
class ProbeTarget:
    channel: dict[str, Any]
    binding: dict[str, Any] | None
    secret: ResolvedSecret | None
    tier: str


@dataclass(frozen=True)
class ModelsList:
    """``GET {base}/models`` 的结果：上游声明的模型 id（去重、排序、截断到 ``MODELS_LIST_LIMIT``）。"""

    models: tuple[str, ...]
    endpoint: str
    duration_ms: int
    truncated: bool


Prober = Callable[[ProbeTarget], Awaitable[ProbeOutcome]]


def auth_headers(channel: dict[str, Any], secret: ResolvedSecret | None) -> dict[str, str]:
    """按渠道的 ``auth_style`` 摆放凭据：bearer / raw 都走 ``Authorization``，header 用自定义头名，none 不带。"""
    style = channel.get("auth_style") or "bearer"
    if style == "none" or secret is None:
        return {}
    if style == "header":
        name = (channel.get("extra_json") or {}).get("auth_header_name")
        return {str(name): secret.value} if name else {}
    if style == "raw":
        return {"Authorization": secret.value}
    return {"Authorization": f"Bearer {secret.value}"}


def _excerpt(text: str | None, secret: str | None) -> str:
    if not text:
        return ""
    # 先脱敏再截断：先截断的话，恰好跨在截断点上的密钥会剩下半截，按完整值替换不到
    clean = _TOKEN_SHAPE.sub(r"\1 ***", scrub(" ".join(text.split()), [secret]) or "")
    return clean[:_EXCERPT]


def _describe(status: int, body: str | None, secret: str | None) -> str | None:
    excerpt = _excerpt(body, secret)
    suffix = f"：{excerpt}" if excerpt else ""
    if status in (401, 403):
        return f"鉴权失败（HTTP {status}）{suffix}"
    return f"上游返回 HTTP {status}{suffix}"


async def _call(method: str, url: str, *, headers: dict[str, str], timeout: float, payload: dict | None = None, secret: str | None = None) -> tuple[ProbeOutcome, httpx.Response | None]:
    started = time.monotonic()

    def elapsed() -> int:
        return int((time.monotonic() - started) * 1000)

    try:
        async with httpx.AsyncClient(transport=_transport, timeout=timeout) as client:
            response = await client.request(method, url, headers=headers, json=payload)
    except httpx.TimeoutException:
        return ProbeOutcome(False, None, elapsed(), endpoint=url, error=f"连接超时（{timeout:g} 秒内无响应）"), None
    except httpx.HTTPError as exc:
        return ProbeOutcome(False, None, elapsed(), endpoint=url, error=f"连接失败：{_excerpt(f'{type(exc).__name__}: {exc}', secret)}"), None
    ok = 200 <= response.status_code < 300
    return ProbeOutcome(ok, response.status_code, elapsed(), endpoint=url, error=None if ok else _describe(response.status_code, response.text, secret)), response


def _llm_base_url(target: ProbeTarget) -> str:
    params = (target.binding or {}).get("params") or {}
    # 绑定参数里的 base_url 覆盖渠道默认端点；留空用渠道的
    base = str(params.get("base_url") or target.channel.get("base_url") or "").strip().rstrip("/")
    if not base:
        raise InvalidInput("missing_base_url", "渠道没有默认端点：请给渠道或绑定填 base_url。")
    return base


async def _price_for(session_factory, binding: dict[str, Any]):
    """绑定的单价：``model_pricing`` 表（含控制台同一套别名归一）→ 绑定参数里的启动兜底价 → None。"""
    from app.gateway.routers import console

    price = console._lookup_pricing(await console._build_pricing_map(session_factory), binding["name"])
    if price is not None:
        return price
    raw = (binding.get("params") or {}).get("pricing")
    if not isinstance(raw, dict) or "input_per_million" not in raw or "output_per_million" not in raw:
        return None
    hit = raw.get("input_cache_hit_per_million")
    try:
        return console._ModelPricing(float(raw["input_per_million"]), float(raw["output_per_million"]), str(raw.get("currency") or "CNY"), None if hit is None else float(hit))
    except (TypeError, ValueError):
        return None


async def _generate_cost(session_factory, binding: dict[str, Any], usage: Any) -> tuple[float | None, str | None]:
    """按响应里的 usage 估一次最小调用的花费与它的币种；查不到价或上游没回 usage 就是 (None, None)（不猜）。"""
    from app.gateway.routers import console

    price = await _price_for(session_factory, binding)
    if price is None or not isinstance(usage, dict):
        return None, None
    prompt, completion = usage.get("prompt_tokens"), usage.get("completion_tokens")
    if not isinstance(prompt, (int, float)) or not isinstance(completion, (int, float)) or isinstance(prompt, bool) or isinstance(completion, bool):
        return None, None
    return console._token_cost(int(prompt), int(completion), price), price.currency


async def _probe_openai_chat(session_factory, target: ProbeTarget) -> ProbeOutcome:
    headers = auth_headers(target.channel, target.secret)
    secret = target.secret.value if target.secret else None
    base = _llm_base_url(target)
    if target.tier == TIER_CONNECT:
        return (await _call("GET", f"{base}/models", headers=headers, timeout=CONNECT_TIMEOUT_SECONDS, secret=secret))[0]

    binding = target.binding or {}
    # 最小计费请求：一条最短消息 + 1 个 output token。不带绑定的高级参数（思考 / responses 等开关）——
    # 探针要验的是「这把 key + 这个端点 + 这个 model 能不能调通」
    payload = {"model": binding["upstream_model"], "messages": [{"role": "user", "content": "ping"}], "max_tokens": 1}
    outcome, response = await _call("POST", f"{base}/chat/completions", headers=headers, payload=payload, timeout=GENERATE_TIMEOUT_SECONDS, secret=secret)
    if outcome.ok and response is not None:
        try:
            usage = response.json().get("usage")
        except ValueError:
            usage = None
        cost, currency = await _generate_cost(session_factory, binding, usage)
        outcome = replace(outcome, estimated_cost=cost, estimated_cost_currency=currency)
    return outcome


async def list_models(channel: dict[str, Any], secret: ResolvedSecret | None) -> ModelsList:
    """用渠道自己的凭据拉 ``GET {base}/models``，回上游声明的模型 id。

    只读：不调 ``check_probe_allowed``、不调 ``record_probe``——不占探活冷却与日额度、不写审计
    （「拉列表 → 保存 → 自动探活」不能撞 10 秒冷却）。前置校验（凭据 / 端点）由调用方走 ``validate``。

    上游失败一律 502 ``models_list_failed``：非 2xx / 超时 / 连接失败用 ``_call`` 已脱敏的错误摘录；
    响应不是 JSON 或没有 ``data`` 数组用固定文案，**不回显响应体**。
    """
    headers = auth_headers(channel, secret)
    base = _llm_base_url(ProbeTarget(channel, None, secret, TIER_CONNECT))
    url = f"{base}/models"
    outcome, response = await _call("GET", url, headers=headers, timeout=CONNECT_TIMEOUT_SECONDS, secret=secret.value if secret else None)
    if not outcome.ok or response is None:
        raise ModelConfigError(502, "models_list_failed", outcome.error or "拉取模型列表失败。")
    try:
        payload = response.json()
    except ValueError:
        raise ModelConfigError(502, "models_list_failed", "上游返回的不是 JSON，无法解析模型列表。") from None
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        raise ModelConfigError(502, "models_list_failed", "上游响应里没有 data 数组，无法解析模型列表。")
    # 只收非空字符串 id：缺 id、id 不是字符串的条目跳过，全部被跳过就是空列表（不当失败）
    ids = sorted({entry["id"] for entry in data if isinstance(entry, dict) and isinstance(entry.get("id"), str) and entry["id"]})
    return ModelsList(tuple(ids[:MODELS_LIST_LIMIT]), url, outcome.duration_ms, len(ids) > MODELS_LIST_LIMIT)


def register_prober(protocol_family: str, prober: Callable[[Any, ProbeTarget], Awaitable[ProbeOutcome]]) -> None:
    """给协议族登记探针实现（adapter 批次落地时调用）。签名带 session factory：估花费要查价目。"""
    if protocol_family in PROBERS:
        raise ValueError(f"protocol family {protocol_family!r} already has a prober")
    PROBERS[protocol_family] = prober


#: 协议族 → 探针实现。对话是这里写的 ``_probe_openai_chat``；工具类协议族随 adapter 的 import 在 ``adapters/probing.py`` 登记。
PROBERS: dict[str, Callable[[Any, ProbeTarget], Awaitable[ProbeOutcome]]] = {OPENAI_CHAT: _probe_openai_chat}


def channel_probe_families() -> list[str]:
    """能在渠道行上直接「探活」的协议族——前端据此决定渠道行渲不渲染那个按钮。

    渠道级探针只有连通档、不带绑定，所以「登记了探针」还不够：工具类协议族（``probing.PROBED_FAMILIES``）
    没有不出钱的只读端点，``validate`` 会显式拒绝——它们只该在具体绑定上用「真实调用」档探活。
    口径与 ``validate`` 的两条 ``probe_unsupported`` 同源，``test_model_config_probing.py`` 守着这条一致性。
    """
    # 这个 import 就是工具类探针的登记动作（见 ``PROBERS`` 上方）：不 import 的话列表里只剩对话协议族
    from app.gateway.model_config.adapters import probing

    return sorted(set(PROBERS) - set(probing.PROBED_FAMILIES))


def probe_families() -> list[str]:
    """登记了探针的全部协议族（含只有「真实调用」一档的工具类）——前端据此决定绑定行渲不渲染「测试」。

    与 ``channel_probe_families`` 的差别：后者只留能在渠道行直接探活的（不出钱的只读端点）。
    """
    from app.gateway.model_config.adapters import probing  # noqa: F401  # import 即工具类探针的登记动作

    return sorted(PROBERS)


def validate(channel: dict[str, Any], binding: dict[str, Any] | None, secret: ResolvedSecret | None, tier: str) -> None:
    """探针前的不变量。先于冷却校验执行：被拒的请求不占冷却额度。"""
    if tier not in TIERS:
        raise InvalidInput("invalid_tier", "探针档位只能是 connect 或 generate。", details={"tiers": list(TIERS)})
    # adapter 的探针随 ``adapters`` 的 import 登记：管理路由可能先于名册时钟被导入，这里补一次 import
    from app.gateway.model_config import adapters
    from app.gateway.model_config.adapters import probing

    family = channel.get("protocol_family")
    if family not in PROBERS:
        raise InvalidInput("probe_unsupported", f"协议族 {family!r} 的探针尚未接入。", details={"protocol_family": family, "supported": sorted(PROBERS)})
    if family in probing.PROBED_FAMILIES:
        # 没有「不出钱的只读端点」：只有真实调用一档，而且必须带着绑定——没有绑定就不知道打哪个端点、用哪个上游模型
        if tier == TIER_CONNECT:
            raise InvalidInput("probe_unsupported", f"协议族 {family!r} 没有不出钱的只读端点：请到具体绑定上用「真实调用」档探活。", details={"protocol_family": family, "tiers": [TIER_GENERATE]})
        if binding is None:
            raise InvalidInput("tier_needs_binding", "这个协议族的探活要指定一条绑定：没有绑定就不知道打哪个端点、用哪个上游模型。")
    adapter = adapters.lookup(family, channel.get("preset"))
    # 无密钥也能用的实现（DuckDuckGo、匿名的 Jina）不要求凭据
    if secret is None and (channel.get("auth_style") or "bearer") != "none" and (adapter is None or adapter.credential_required):
        raise InvalidInput("credential_missing", "该渠道没有可用凭据：请先添加一条凭据，或把鉴权方式设为 none。")
    if binding is None and tier == TIER_GENERATE:
        raise InvalidInput("tier_needs_binding", "真实生成档要指定一条绑定（渠道级探针只做连通 / 鉴权）。")
    if family == OPENAI_CHAT:
        # 渠道与绑定都没填端点是要管理员改的输入错误：在这里（冷却校验之前）就拒，不占冷却额度、不落探活结论
        _llm_base_url(ProbeTarget(channel, binding, secret, tier))


async def run(session_factory, *, channel: dict[str, Any], binding: dict[str, Any] | None, secret: ResolvedSecret | None, tier: str = TIER_CONNECT) -> ProbeOutcome:
    validate(channel, binding, secret, tier)
    return await PROBERS[channel["protocol_family"]](session_factory, ProbeTarget(channel, binding, secret, tier))


__all__ = [
    "CONNECT_TIMEOUT_SECONDS",
    "GENERATE_TIMEOUT_SECONDS",
    "MODELS_LIST_LIMIT",
    "PROBERS",
    "TIER_CONNECT",
    "TIER_GENERATE",
    "TIERS",
    "ModelsList",
    "ProbeOutcome",
    "ProbeTarget",
    "auth_headers",
    "channel_probe_families",
    "list_models",
    "probe_families",
    "register_prober",
    "run",
    "validate",
]
