"""渠道密钥：``env`` 引用与 AES-GCM 密文两种来源，以及「不得出现密钥」的通用守卫。

- ``env``：只存变量名，运行时从宿主 env 解析，迁移不复制任何明文；
- ``encrypted``：复用 ``CREDENTIAL_ENCRYPTION_KEY``（``app.gateway.auth.crypto``）；主密钥未配置时
  禁止新建 encrypted 凭据并给出提示，``env`` 引用不受影响。

读接口永不回读 ``secret_enc``；展示与审计只用 ``last4``。
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from typing import Any

from pydantic import ValidationError

from app.gateway.auth.crypto import CredentialEncryption
from app.gateway.model_config.errors import InvalidInput

_MASTER_KEY_ENV = "CREDENTIAL_ENCRYPTION_KEY"

# 参数 / 配置 JSON 里按分段命中的密钥段。分段按 ``_`` / ``-`` 与驼峰边界切（``accessToken`` 与 ``access_token``
# 是同一个字段的两种拼法，不能只拦一种）。``max_tokens`` / ``top_p`` / ``token_budget`` / ``monkey`` 这类正常参数
# 不含这些段，不会误伤；``api_key`` / ``x-api-key`` / ``openai_api_key`` / ``secret`` / ``password`` /
# ``access_key`` / ``apikey`` / ``authorization`` / ``bearer`` 都会命中。前端的 ``SECRET_SEGMENTS`` /
# ``SECRET_LAST_SEGMENTS`` 与分段规则（``core/console/model-config/schema-form.ts``）逐项镜像。
_SECRET_SEGMENTS = frozenset({"key", "apikey", "secret", "password", "passwd", "credential", "credentials", "authorization", "bearer"})
#: 只在作为整键或最后一段时才是密钥的段：
#: - ``token``：``token`` / ``access_token`` / ``refresh_token`` / ``auth-token`` 是密钥；放进上面的集合会把
#:   ``token_budget`` / ``max_token`` 这类预算参数一并当成密钥。
#: - ``auth``：``auth`` / ``x_auth`` / ``basic_auth`` / ``proxy_auth`` 这类鉴权字段是密钥；``auth_header_name``
#:   （渠道配置里合法存在的鉴权头名，如 ``X-Api-Key``）不是。
_SECRET_LAST_SEGMENTS = frozenset({"token", "auth"})
#: 明确放行的非密钥键（按 ``_segments`` 归一化后的整键比对，大小写 / 连字符 / 驼峰写法都落到同一项）：
#: OAuth 端点 URL——授权页地址与令牌端点地址是普通配置，不是凭据；``authorization_url`` 只是碰巧含有
#: ``authorization`` 段才被误判。不用「以 url 结尾就放行」这类宽规则：``secret_url`` / ``api_key_url`` 仍是密钥。
#: 前端的 ``NON_SECRET_KEYS``（``core/console/model-config/schema-form.ts``）逐项镜像。
_NON_SECRET_KEYS = frozenset({"authorization_url", "auth_url", "authorize_url", "token_url"})
_MASK = "***"

#: 驼峰边界：``aB``（access|Token）与 ``ABc``（API|Key）两处，与前端 ``secretSegments`` 是同一套规则
_CAMEL_LOWER_UPPER = re.compile(r"([a-z0-9])([A-Z])")
_CAMEL_ACRONYM = re.compile(r"([A-Z]+)([A-Z][a-z])")


def master_key_configured() -> bool:
    return bool(os.getenv(_MASTER_KEY_ENV, "").strip())


def _encryption() -> CredentialEncryption:
    try:
        return CredentialEncryption()
    except ValueError as exc:
        raise InvalidInput("master_key_missing", "未配置 CREDENTIAL_ENCRYPTION_KEY，无法保存加密凭据；请先在部署环境配置主密钥，或改用 env 引用。") from exc


def encrypt_secret(plaintext: str) -> str:
    """AES-GCM 加密，返回 base64 密文。主密钥缺失时 422。"""
    return _encryption().encrypt(plaintext)


def decrypt_secret(secret_enc: str) -> str:
    return _encryption().decrypt(secret_enc)


def resolve_env_secret(env_var: str) -> str | None:
    """从宿主 env 解析引用；未设置或为空返回 None。"""
    value = os.getenv(env_var)
    if value is None or not value.strip():
        return None
    return value.strip()


def last4(value: str | None) -> str | None:
    """末四位给管理员辨认密钥用。不足四位时「末四位」就是整个密钥，一律掩码——这一列会回给前端、进审计。"""
    if not value:
        return None
    return value[-4:] if len(value) >= 4 else _MASK


def _segments(key: str) -> list[str]:
    """键名切段：``_`` / ``-`` 与驼峰边界都切，大小写不敏感（``xApiKey`` → ``x`` / ``api`` / ``key``）。"""
    spaced = _CAMEL_ACRONYM.sub(r"\1_\2", _CAMEL_LOWER_UPPER.sub(r"\1_\2", key.strip()))
    return [segment for segment in re.split(r"[-_]+", spaced.lower()) if segment]


def looks_like_secret_key(key: str) -> bool:
    segments = _segments(key)
    if "_".join(segments) in _NON_SECRET_KEYS:
        return False
    return bool(set(segments) & _SECRET_SEGMENTS) or (bool(segments) and segments[-1] in _SECRET_LAST_SEGMENTS)


def find_secret_keys(value: Any, *, path: str = "") -> list[str]:
    """递归找出所有「看起来是密钥」的键路径，供写入口拒绝与审计前擦除。"""
    hits: list[str] = []
    if isinstance(value, dict):
        for key, inner in value.items():
            where = f"{path}.{key}" if path else str(key)
            if looks_like_secret_key(str(key)):
                hits.append(where)
            else:
                hits.extend(find_secret_keys(inner, path=where))
    elif isinstance(value, list):
        for index, inner in enumerate(value):
            hits.extend(find_secret_keys(inner, path=f"{path}[{index}]"))
    return hits


def assert_no_secret_keys(value: Any, *, what: str) -> None:
    hits = find_secret_keys(value)
    if hits:
        raise InvalidInput("secret_field_not_allowed", f"{what} 不允许出现密钥字段；密钥请保存为渠道凭据。", details={"fields": hits})


def scrub(value: str | None, secrets: Iterable[str | None]) -> str | None:
    """把已知密钥值的出现替换成掩码——探针错误信息可能回显鉴权头，落库前先擦。"""
    if not value:
        return value
    cleaned = value
    for secret in secrets:
        if secret and len(secret) >= 4:
            cleaned = cleaned.replace(secret, _MASK)
    return cleaned


def redact_error(exc: Exception, secrets: Iterable[str | None] = ()) -> str:
    """异常 → 可落库的一行说明：类型 + 消息，密钥值已擦，pydantic 的 ``input`` 不带。"""
    if isinstance(exc, ValidationError):
        parts = []
        for err in exc.errors():
            loc = ".".join(str(item) for item in err.get("loc", ())) or "(root)"
            parts.append(f"{loc}: {err.get('msg', '')}")
        return scrub("; ".join(parts), secrets)
    return scrub(f"{type(exc).__name__}: {exc}", secrets)
