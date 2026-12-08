"""渠道密钥：``env`` 引用与 AES-GCM 密文两种来源，以及「不得出现密钥」的通用守卫。

- ``env``：只存变量名，运行时从宿主 env 解析，迁移不复制任何明文；
- ``encrypted``：复用 ``CREDENTIAL_ENCRYPTION_KEY``（``app.gateway.auth.crypto``）；主密钥未配置时
  禁止新建 encrypted 凭据并给出提示，``env`` 引用不受影响。

读接口永不回读 ``secret_enc``；展示与审计只用 ``last4``。
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from typing import Any

from pydantic import ValidationError

from app.gateway.auth.crypto import CredentialEncryption
from app.gateway.model_config.errors import InvalidInput

_MASTER_KEY_ENV = "CREDENTIAL_ENCRYPTION_KEY"

# 参数 / 配置 JSON 里按蛇形分段命中的密钥段。``max_tokens`` / ``top_p`` 这类正常参数不含这些段，
# 所以不会误伤；``api_key`` / ``openai_api_key`` / ``secret`` / ``password`` / ``access_key`` 都会命中。
_SECRET_SEGMENTS = frozenset({"key", "secret", "password", "passwd", "credential", "credentials", "private_key"})
_MASK = "***"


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
    if not value:
        return None
    return value[-4:]


def looks_like_secret_key(key: str) -> bool:
    return bool(set(key.lower().strip().split("_")) & _SECRET_SEGMENTS)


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
