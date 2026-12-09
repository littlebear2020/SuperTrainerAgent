"""渠道密钥：env / encrypted 两种来源、主密钥缺失拒绝写入、密钥字段守卫与擦除（model-config 批次 1a）。

对应计划验证清单「secrets：env 解析、encrypted 往返、主密钥缺失拒绝写入」。
测试里的主密钥与密钥值都是现场随机生成的占位串，不是真实凭据。
"""

from __future__ import annotations

import secrets as pysecrets

import pytest
from pydantic import BaseModel, ValidationError

from app.gateway.model_config import secrets as mod
from app.gateway.model_config.errors import InvalidInput


@pytest.fixture()
def master_key(monkeypatch: pytest.MonkeyPatch) -> str:
    key = pysecrets.token_hex(32)
    monkeypatch.setenv("CREDENTIAL_ENCRYPTION_KEY", key)
    return key


@pytest.fixture()
def no_master_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CREDENTIAL_ENCRYPTION_KEY", raising=False)


class TestMasterKey:
    def test_configured(self, master_key: str) -> None:
        assert mod.master_key_configured() is True

    def test_missing(self, no_master_key: None) -> None:
        assert mod.master_key_configured() is False


class TestEncrypted:
    def test_round_trip(self, master_key: str) -> None:
        plaintext = "sk-" + pysecrets.token_hex(12)
        enc = mod.encrypt_secret(plaintext)
        assert enc != plaintext and plaintext not in enc
        assert mod.decrypt_secret(enc) == plaintext

    def test_ciphertext_differs_per_call(self, master_key: str) -> None:
        assert mod.encrypt_secret("same-input") != mod.encrypt_secret("same-input")

    def test_missing_master_key_refuses_to_write(self, no_master_key: None) -> None:
        with pytest.raises(InvalidInput) as exc:
            mod.encrypt_secret("anything")
        assert exc.value.status == 422
        assert exc.value.code == "master_key_missing"
        assert "CREDENTIAL_ENCRYPTION_KEY" in exc.value.message

    def test_env_reference_unaffected_by_missing_master_key(self, no_master_key: None, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SOME_CHANNEL_KEY", "  abc  ")
        assert mod.resolve_env_secret("SOME_CHANNEL_KEY") == "abc"


class TestEnvResolve:
    def test_unset_or_blank_is_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("SOME_CHANNEL_KEY", raising=False)
        assert mod.resolve_env_secret("SOME_CHANNEL_KEY") is None
        monkeypatch.setenv("SOME_CHANNEL_KEY", "   ")
        assert mod.resolve_env_secret("SOME_CHANNEL_KEY") is None


class TestLast4:
    def test_last4(self) -> None:
        assert mod.last4("abcdefgh1234") == "1234"
        assert mod.last4(None) is None
        assert mod.last4("") is None

    def test_short_secret_is_masked_not_echoed(self) -> None:
        """不足四位时「末四位」就是整个密钥——secret_last4 是普通列，会回给前端、进审计，不能回显全值。"""
        assert mod.last4("ab") == "***"
        assert mod.last4("abc") == "***"
        assert mod.last4("abcd") == "abcd"


class TestSecretKeyDetection:
    @pytest.mark.parametrize("key", ["api_key", "API_KEY", "openai_api_key", "secret", "password", "access_key", "private_key", "client_secret", "signing_private_key"])
    def test_secret_like_keys(self, key: str) -> None:
        assert mod.looks_like_secret_key(key) is True

    @pytest.mark.parametrize("key", ["token", "access_token", "refresh_token", "auth_token", "id_token", "apikey", "x_apikey", "x-api-key", "auth-token", "X-Api-Key"])
    def test_token_and_apikey_are_secrets_however_spelled(self, key: str) -> None:
        """``access_token`` 这类字段以前因为集合里没有 ``token`` 被当普通参数放行，明文能写进绑定参数；
        连字符写法（``x-api-key`` / ``auth-token``）两头都要认。"""
        assert mod.looks_like_secret_key(key) is True

    @pytest.mark.parametrize("key", ["max_tokens", "top_p", "temperature", "base_url", "model", "monkey", "token_budget", "num_tokens", "input_tokens", "keyframe", "hot-keyboard"])
    def test_ordinary_keys(self, key: str) -> None:
        assert mod.looks_like_secret_key(key) is False

    @pytest.mark.parametrize("key", ["authorization", "Authorization", "x_authorization", "proxy-authorization", "bearer", "bearer_token", "auth", "x_auth", "basic_auth", "proxy_auth"])
    def test_auth_header_names_are_secrets(self, key: str) -> None:
        """鉴权头名当键名（``{"authorization": "Bearer sk-…"}`` / ``{"auth": "…"}``）以前按普通参数放行，
        明文能写进绑定参数 / 渠道配置并回给前端。``auth`` 只在整键或末段时才算，``auth_header_name`` 不是。"""
        assert mod.looks_like_secret_key(key) is True

    @pytest.mark.parametrize("key", ["accessToken", "refreshToken", "authToken", "apiKey", "xApiKey", "APIKey", "clientSecret", "privateKey", "signingPrivateKey"])
    def test_camel_case_spellings_are_secrets(self, key: str) -> None:
        """驼峰写法与下划线写法是同一个字段的两种拼法：``access_token`` 拦、``accessToken`` 不拦就是绕过。"""
        assert mod.looks_like_secret_key(key) is True

    @pytest.mark.parametrize("key", ["maxTokens", "topP", "inputTokens", "tokenBudget", "displayName", "baseUrl", "monkey", "keyframe", "hotKeyboard", "auth_header_name", "auth_style", "authHeaderName", ""])
    def test_camel_case_ordinary_keys(self, key: str) -> None:
        """驼峰切段不改变预算 / 计数类参数的判定；``auth_header_name`` 是鉴权头名（渠道配置里的合法键），不是密钥。"""
        assert mod.looks_like_secret_key(key) is False

    @pytest.mark.parametrize("key", ["authorization_url", "auth_url", "authorize_url", "token_url", "Authorization-Url", "authUrl", "authorizeURL", "TokenUrl", "AUTHORIZATION_URL"])
    def test_oauth_endpoint_urls_are_not_secrets(self, key: str) -> None:
        """OAuth 端点 URL（授权页地址 / 令牌端点地址）是普通配置，不是凭据：``authorization_url`` 只是碰巧
        含有 ``authorization`` 段才被误判成密钥。放行走明确白名单（整键归一化后比对），大小写 / 连字符 / 驼峰
        写法都落到同一项。"""
        assert mod.looks_like_secret_key(key) is False

    @pytest.mark.parametrize("key", ["secret_url", "api_key_url", "access_key_url", "password_url", "bearer_url", "client_secret_url", "private_key_url", "credential_url", "authorization_token_url"])
    def test_urls_that_still_carry_a_secret_segment_are_secrets(self, key: str) -> None:
        """白名单只放行四个 OAuth 端点名，不用「以 url 结尾就放行」这类宽规则：带密钥段的 URL 字段
        （``secret_url`` / ``api_key_url`` …）仍按密钥拦。"""
        assert mod.looks_like_secret_key(key) is True

    @pytest.mark.parametrize("key", ["Authorization", "auth", "bearer", "accessToken", "clientSecret", "api_key", "access_token", "private_key"])
    def test_brief_regression_names_stay_secrets(self, key: str) -> None:
        """白名单不能波及这些真密钥 / 鉴权头名（上面各组用例已覆盖，这里按验收清单逐个点名锁一遍）。"""
        assert mod.looks_like_secret_key(key) is True

    def test_find_is_recursive_and_reports_paths(self) -> None:
        value = {"a": {"api_key": 1, "b": [{"password": 2}], "max_tokens": 3, "token_budget": 4}, "description": {"nested": {"token": "x"}}}
        assert mod.find_secret_keys(value) == ["a.api_key", "a.b[0].password", "description.nested.token"]

    def test_find_reports_auth_header_and_camel_case_paths(self) -> None:
        value = {"extra": {"clientSecret": "x", "maxTokens": 1}, "headers": {"Authorization": "Bearer sk-x"}, "auth_header_name": "X-Api-Key"}
        assert mod.find_secret_keys(value) == ["extra.clientSecret", "headers.Authorization"]

    def test_find_skips_whitelisted_url_keys_but_still_descends(self) -> None:
        """白名单只放行这个键名本身：它下面挂着的值照样递归检查（``token_url`` 里藏 ``api_key`` 仍要报出来）。"""
        value = {"oauth": {"authorization_url": "https://idp.example/authorize", "token_url": {"api_key": "x"}}}
        assert mod.find_secret_keys(value) == ["oauth.token_url.api_key"]

    def test_assert_raises_without_values(self) -> None:
        with pytest.raises(InvalidInput) as exc:
            mod.assert_no_secret_keys({"extra": {"api_key": "super-secret-value"}}, what="审计")
        assert exc.value.details == {"fields": ["extra.api_key"]}
        assert "super-secret-value" not in str(exc.value.details)
        mod.assert_no_secret_keys({"max_tokens": 10}, what="审计")


class TestScrub:
    def test_replaces_known_secret_values(self) -> None:
        assert mod.scrub("Authorization: Bearer abcd1234efgh failed", ["abcd1234efgh"]) == "Authorization: Bearer *** failed"
        assert mod.scrub("no match here", ["zzzz"]) == "no match here"

    def test_short_or_empty_secrets_are_ignored(self) -> None:
        assert mod.scrub("abc def", ["abc", "", None]) == "abc def"
        assert mod.scrub(None, ["abcd1234"]) is None

    def test_validation_error_redaction_has_no_input(self) -> None:
        class M(BaseModel):
            n: int

        with pytest.raises(ValidationError) as exc:
            M(n="hunter2")
        text = mod.redact_error(exc.value)
        assert "n:" in text and "hunter2" not in text

    def test_redact_error_scrubs_secrets_from_messages(self) -> None:
        try:
            raise RuntimeError("bad key fake-key-12345678")
        except RuntimeError as exc:
            assert mod.redact_error(exc, ["fake-key-12345678"]) == "RuntimeError: bad key ***"


def test_uses_the_same_master_key_as_user_channel_crypto(master_key: str) -> None:
    """与用户渠道凭据共用 CREDENTIAL_ENCRYPTION_KEY：这里加密的，auth.crypto 能解。"""
    from app.gateway.auth.crypto import CredentialEncryption

    enc = mod.encrypt_secret("shared-key-material")
    assert CredentialEncryption().decrypt(enc) == "shared-key-material"
