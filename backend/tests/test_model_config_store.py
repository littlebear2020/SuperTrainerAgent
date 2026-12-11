"""model-config store：渠道 / 凭据 / 绑定的读写、版本戳、乐观锁、停用守卫、reorder 与审计。

计划：docs/plans/2026-12-08-model-config-plan.md 批次 1a。对应验证清单
「store：CRUD、乐观锁 409、同能力 priority 唯一、凭据 active 唯一、系统默认唯一」
「两个管理员并发保存 → 第二个 409」「/reorder 在唯一约束下不冲突」「停用被引用的模型 → 拒绝并给出引用点」
的 store 层。探针与 seed 见 ``test_model_config_probe_and_seed.py``。

测试里的密钥值都是现场生成的占位串。
"""

from __future__ import annotations

import asyncio
import secrets as pysecrets

import pytest
import pytest_asyncio
import sqlalchemy as sa

from app.gateway.model_config.errors import Conflict, InvalidInput, Missing
from app.gateway.model_config.refs import ModelReference
from app.gateway.model_config.store import ModelConfigStore
from deerflow.config.app_config import AppConfig
from deerflow.config.model_config import ModelConfig
from deerflow.config.sandbox_config import SandboxConfig
from deerflow.persistence.engine import close_engine, get_session_factory, init_engine
from deerflow.persistence.media_pricing.model import MediaPricingRow
from deerflow.persistence.model_channel.model import CapabilityBindingRow, ModelChannelCredentialRow, ModelChannelRow
from deerflow.persistence.model_pricing.model import ModelPricingRow

ADMIN = "admin-1"


def _config(**extra) -> AppConfig:
    # mode_defaults 在加载期校验「默认模型必须存在且属于该模式」，所以 m-a 带 flash 模式
    models = extra.pop("models", [ModelConfig(name="m-a", use="u", model="up-a", modes=["flash"]), ModelConfig(name="m-b", use="u", model="up-b")])
    return AppConfig(sandbox=SandboxConfig(use="local"), models=models, **extra)


@pytest_asyncio.fixture()
async def db(tmp_path):
    await init_engine("sqlite", url=f"sqlite+aiosqlite:///{tmp_path / 'store.db'}", sqlite_dir=str(tmp_path))
    try:
        yield get_session_factory()
    finally:
        await close_engine()


@pytest.fixture()
def store(db) -> ModelConfigStore:
    return ModelConfigStore(db, actor=ADMIN)


@pytest.fixture()
def master_key(monkeypatch: pytest.MonkeyPatch) -> str:
    key = pysecrets.token_hex(32)
    monkeypatch.setenv("CREDENTIAL_ENCRYPTION_KEY", key)
    return key


async def _rows(model):
    async with get_session_factory()() as session:
        return list((await session.execute(sa.select(model))).scalars().all())


async def _channel(store: ModelConfigStore, name: str = "360", **kw) -> dict:
    return await store.create_channel(name=name, protocol_family=kw.pop("protocol_family", "openai_chat"), **kw)


async def _llm(store: ModelConfigStore, channel: dict, name: str, model: str, **kw) -> dict:
    return await store.create_binding(channel_id=channel["id"], capability="llm", name=name, upstream_model=model, **kw)


async def _park_default(store: ModelConfigStore) -> dict:
    """在另一个渠道上先放一条默认绑定：首条启用的对话模型绑定会自动成为系统默认，
    测试「停用非默认绑定」的用例要先把默认位占掉。"""
    return await _llm(store, await _channel(store, "park"), "sys", "up-sys")


# ---------------------------------------------------------------------------
# 渠道
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_channel_crud_and_version_stamp(store: ModelConfigStore) -> None:
    assert await store.registry_version() == 0
    channel = await _channel(store, base_url="https://api.360.cn/v1", preset="qihu")
    assert channel["name"] == "360" and channel["enabled"] is True and channel["version"] == 1
    assert channel["credentials"] == []
    assert await store.registry_version() == 1

    listed = await store.list_channels()
    assert [c["id"] for c in listed] == [channel["id"]]

    updated = await store.update_channel(channel["id"], version=1, patch={"sort_order": 5, "extra_json": {"skill_env_exports": ["QIHU_API_KEY"]}})
    assert updated["sort_order"] == 5 and updated["version"] == 2
    assert updated["extra_json"] == {"skill_env_exports": ["QIHU_API_KEY"]}
    assert await store.registry_version() == 2
    assert (await store.get_channel(channel["id"]))["name"] == "360"


@pytest.mark.asyncio
async def test_channel_name_unique_and_validation(store: ModelConfigStore) -> None:
    await _channel(store, "360")
    with pytest.raises(Conflict) as dup:
        await _channel(store, "360")
    assert dup.value.code == "name_taken" and dup.value.status == 409

    with pytest.raises(InvalidInput) as blank:
        await _channel(store, "   ")
    assert blank.value.code == "invalid_name"
    with pytest.raises(InvalidInput) as url:
        await _channel(store, "bad", base_url="ftp://nope")
    assert url.value.code == "invalid_base_url"
    with pytest.raises(InvalidInput) as auth:
        await _channel(store, "bad", auth_style="header")  # 自定义 header 必须给出头名
    assert auth.value.code == "missing_auth_header"
    with pytest.raises(InvalidInput) as shape:
        await _channel(store, "bad", protocol_family="sse_tts")
    assert shape.value.code == "no_capability_for_channel"
    assert await store.list_channels() and len(await store.list_channels()) == 1


@pytest.mark.asyncio
async def test_channel_name_is_a_display_name(store: ModelConfigStore) -> None:
    """渠道名是给管理员看的，中间可以带空白（「OpenAI 兼容网关」「Jina Reader」）；首尾空白自动去掉。"""
    channel = await _channel(store, "OpenAI 兼容网关")
    assert channel["name"] == "OpenAI 兼容网关"
    renamed = await store.update_channel(channel["id"], version=channel["version"], patch={"name": "  Jina Reader  "})
    assert renamed["name"] == "Jina Reader"
    with pytest.raises(InvalidInput) as blank:
        await _channel(store, " \t ")
    assert blank.value.code == "invalid_name"
    with pytest.raises(InvalidInput) as dot:
        await _channel(store, ".hidden")
    assert dot.value.code == "invalid_name"


@pytest.mark.asyncio
async def test_tool_binding_upstream_model_is_a_label_but_model_and_voice_ids_stay_strict(store: ModelConfigStore) -> None:
    """search / fetch 工具没有「模型」可发，``upstream_model`` 只是显示标签（seed 写的就是渠道名）；
    对话模型 / 音色 id 是要发给上游的标识，仍然不能带空白。"""
    jina = await _channel(store, "jina", protocol_family="reader_fetch", preset="jina", auth_style="bearer")
    binding = await store.create_binding(channel_id=jina["id"], capability="fetch", name="Jina 抓取", upstream_model="Jina Reader")
    assert binding["upstream_model"] == "Jina Reader"
    with pytest.raises(InvalidInput) as strict:
        await _llm(store, await _channel(store, "360"), "m-a", "up a")
    assert strict.value.code == "invalid_upstream_model"


@pytest.mark.asyncio
async def test_channel_update_missing_and_404(store: ModelConfigStore) -> None:
    with pytest.raises(Missing) as exc:
        await store.update_channel("nope", version=1, patch={"enabled": False})
    assert exc.value.status == 404


@pytest.mark.asyncio
async def test_channel_protocol_family_is_frozen_once_bound(store: ModelConfigStore) -> None:
    """渠道下已有绑定时不能改协议族——绑定是按「能力 × 协议族」校验过的。"""
    channel = await _channel(store)
    await _llm(store, channel, "a", "up-a")
    with pytest.raises(InvalidInput) as exc:
        await store.update_channel(channel["id"], version=channel["version"], patch={"protocol_family": "ark_async_task", "preset": "ark"})
    assert exc.value.code == "protocol_family_in_use"
    moved = await store.update_channel(channel["id"], version=channel["version"], patch={"protocol_family": "openai_chat", "preset": "qihu"})
    assert moved["preset"] == "qihu"


# ---------------------------------------------------------------------------
# 凭据
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_env_credential_and_secret_resolution(store: ModelConfigStore, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MC_TEST_KEY", "fake-key-abcd9876")
    channel = await _channel(store)
    cred = await store.add_credential(channel["id"], source="env", env_var="MC_TEST_KEY", label="prod")
    assert cred["source"] == "env" and cred["env_var"] == "MC_TEST_KEY" and cred["active"] is True
    assert cred["secret_last4"] == "9876"
    assert "secret_enc" not in cred and "sk-live" not in str(cred)

    resolved = await store.resolve_channel_secret(channel["id"])
    assert resolved is not None and resolved.value == "fake-key-abcd9876" and resolved.source == "env"

    monkeypatch.delenv("MC_TEST_KEY")
    assert await store.resolve_channel_secret(channel["id"]) is None


@pytest.mark.asyncio
async def test_env_credential_without_env_value_is_stored_but_unresolved(store: ModelConfigStore, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MC_UNSET_KEY", raising=False)
    channel = await _channel(store)
    cred = await store.add_credential(channel["id"], source="env", env_var="MC_UNSET_KEY")
    assert cred["secret_last4"] is None
    assert await store.resolve_channel_secret(channel["id"]) is None


@pytest.mark.asyncio
async def test_encrypted_credential_requires_master_key(store: ModelConfigStore, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CREDENTIAL_ENCRYPTION_KEY", raising=False)
    channel = await _channel(store)
    with pytest.raises(InvalidInput) as exc:
        await store.add_credential(channel["id"], source="encrypted", secret="fake-key-wxyz4321")
    assert exc.value.code == "master_key_missing" and exc.value.status == 422
    assert (await store.list_channels())[0]["credentials"] == []


@pytest.mark.asyncio
async def test_encrypted_credential_round_trip_and_no_readback(store: ModelConfigStore, master_key: str) -> None:
    channel = await _channel(store)
    secret = "sk-live-" + pysecrets.token_hex(8)
    cred = await store.add_credential(channel["id"], source="encrypted", secret=secret, label="paste")
    assert cred["secret_last4"] == secret[-4:] and cred["env_var"] is None
    resolved = await store.resolve_channel_secret(channel["id"])
    assert resolved is not None and resolved.value == secret and resolved.source == "encrypted"
    listed = str(await store.list_channels())
    assert secret not in listed and "secret_enc" not in listed
    # 密文只存在于库里的那一行；读接口与列表都不带它
    from deerflow.persistence.model_channel.model import ModelChannelCredentialRow

    (row,) = await _rows(ModelChannelCredentialRow)
    assert row.secret_enc and secret not in row.secret_enc


@pytest.mark.asyncio
async def test_credential_rotation_keeps_single_active(store: ModelConfigStore, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MC_OLD", "old-key-1111")
    monkeypatch.setenv("MC_NEW", "new-key-2222")
    channel = await _channel(store)
    first = await store.add_credential(channel["id"], source="env", env_var="MC_OLD")
    assert first["active"] is True, "第一条凭据自动成为 active"
    second = await store.add_credential(channel["id"], source="env", env_var="MC_NEW")
    assert second["active"] is True
    creds = {c["id"]: c for c in (await store.get_channel(channel["id"]))["credentials"]}
    assert creds[first["id"]]["active"] is False and creds[second["id"]]["active"] is True
    assert (await store.resolve_channel_secret(channel["id"])).value == "new-key-2222"

    # 手动切回旧凭据；停用当前 active 后渠道没有可用凭据
    reactivated = await store.update_credential(channel["id"], first["id"], version=creds[first["id"]]["version"], active=True)
    assert reactivated["active"] is True
    assert (await store.resolve_channel_secret(channel["id"])).value == "old-key-1111"
    await store.update_credential(channel["id"], first["id"], version=reactivated["version"], active=False)
    assert await store.resolve_channel_secret(channel["id"]) is None


@pytest.mark.asyncio
async def test_credential_input_validation(store: ModelConfigStore, master_key: str, monkeypatch: pytest.MonkeyPatch) -> None:
    channel = await _channel(store)
    with pytest.raises(InvalidInput) as env:
        await store.add_credential(channel["id"], source="env", env_var="lower-case")
    assert env.value.code == "invalid_env_var"
    with pytest.raises(InvalidInput) as leak:
        await store.add_credential(channel["id"], source="env", env_var="OK_VAR", secret="should-not-be-here")
    assert leak.value.code == "env_credential_has_secret"
    with pytest.raises(InvalidInput) as empty:
        await store.add_credential(channel["id"], source="encrypted", secret="   ")
    assert empty.value.code == "empty_secret"
    with pytest.raises(InvalidInput) as ref:
        await store.add_credential(channel["id"], source="encrypted", secret="abc", env_var="SOME_VAR")
    assert ref.value.code == "encrypted_credential_has_env"
    assert await store.list_channels() and (await store.list_channels())[0]["credentials"] == []


@pytest.mark.asyncio
async def test_delete_credential(store: ModelConfigStore, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MC_KEY", "k-1234")
    channel = await _channel(store)
    cred = await store.add_credential(channel["id"], source="env", env_var="MC_KEY")
    other = await _channel(store, "other")
    with pytest.raises(Missing) as stranger:
        await store.delete_credential(other["id"], cred["id"], version=cred["version"])
    assert stranger.value.code == "credential_not_found"
    with pytest.raises(Conflict):
        await store.delete_credential(channel["id"], cred["id"], version=cred["version"] + 1)
    assert len((await store.get_channel(channel["id"]))["credentials"]) == 1, "被拒的删除不落库"
    await store.delete_credential(channel["id"], cred["id"], version=cred["version"])
    assert (await store.get_channel(channel["id"]))["credentials"] == []
    assert await store.resolve_channel_secret(channel["id"]) is None


# ---------------------------------------------------------------------------
# 绑定
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_binding_priority_defaults_and_explicit_conflict(store: ModelConfigStore) -> None:
    channel = await _channel(store)
    a = await _llm(store, channel, "a", "up-a")
    b = await _llm(store, channel, "b", "up-b", is_system_default=True)
    c = await _llm(store, channel, "c", "up-c", priority=5)
    assert (a["priority"], b["priority"], c["priority"]) == (1, 2, 5)
    with pytest.raises(Conflict) as taken:
        await _llm(store, channel, "d", "up-d", priority=2)
    assert taken.value.code == "priority_taken"
    d = await _llm(store, channel, "d", "up-d")
    assert d["priority"] == 6, "不指定时取该能力的 max+1"


@pytest.mark.asyncio
async def test_system_default_only_for_llm_and_unique(store: ModelConfigStore) -> None:
    channel = await _channel(store)
    other = await _channel(store, "other")
    with pytest.raises(InvalidInput) as exc:
        await store.create_binding(channel_id=channel["id"], capability="tts", name="v", upstream_model="x", is_system_default=True)
    assert exc.value.code == "system_default_not_allowed"

    first = await _llm(store, channel, "a", "up-a", is_system_default=True)
    second = await _llm(store, other, "b", "up-b", is_system_default=True)
    assert (await store.get_binding(first["id"]))["is_system_default"] is False
    assert (await store.get_binding(second["id"]))["is_system_default"] is True
    listed = [b for b in await store.list_bindings("llm") if b["is_system_default"]]
    assert [b["id"] for b in listed] == [second["id"]]


@pytest.mark.asyncio
async def test_llm_name_and_model_unique_across_channels(store: ModelConfigStore) -> None:
    one = await _channel(store, "one")
    two = await _channel(store, "two")
    await _park_default(store)
    await _llm(store, one, "shared", "up-1")
    with pytest.raises(Conflict) as name:
        await _llm(store, two, "shared", "up-2")
    assert name.value.code == "name_taken"
    with pytest.raises(Conflict) as model:
        await _llm(store, two, "other", "up-1")
    assert model.value.code == "model_taken"
    # 停用的绑定同样占着名字：名册以库为准，改用重新启用而不是重建
    shared = next(binding for binding in await store.list_bindings("llm") if binding["name"] == "shared")
    await store.update_binding(shared["id"], version=shared["version"], patch={"enabled": False})
    with pytest.raises(Conflict):
        await _llm(store, two, "shared", "up-9")


@pytest.mark.asyncio
async def test_a_database_constraint_violation_becomes_an_integrity_conflict(store: ModelConfigStore) -> None:
    """应用层没先查出来的唯一键冲突由库层兜住，翻成 409 ``integrity_conflict``，而不是把 ``IntegrityError`` 漏成 500。

    对话模型的注册名 / model 在应用层先查过（``name_taken`` / ``model_taken``），其余能力没有这一层：
    同渠道、同能力、同上游模型的第二条绑定只有库里的唯一约束拦得住。
    """
    channel = await _channel(store, "360 TTS", protocol_family="sse_tts", preset="qihu")
    first = await store.create_binding(channel_id=channel["id"], capability="tts", name="女声 A", upstream_model="zh_female_a", params={"gender": "female"})
    version_before = await store.registry_version()

    with pytest.raises(Conflict) as exc:
        await store.create_binding(channel_id=channel["id"], capability="tts", name="女声 A（重复）", upstream_model="zh_female_a", params={"gender": "female"})
    assert exc.value.code == "integrity_conflict"
    assert exc.value.status == 409
    # 整笔回滚：第二条没留下，名册版本戳也没被抬
    assert [b["id"] for b in await store.list_bindings("tts")] == [first["id"]]
    assert await store.registry_version() == version_before


@pytest.mark.asyncio
async def test_binding_validation(store: ModelConfigStore) -> None:
    channel = await _channel(store)
    with pytest.raises(Missing):
        await _llm(store, {"id": "nope"}, "a", "up-a")
    with pytest.raises(InvalidInput) as cap:
        await store.create_binding(channel_id=channel["id"], capability="teleport", name="x", upstream_model="y")
    assert cap.value.code == "unknown_capability"
    with pytest.raises(InvalidInput) as combo:
        await store.create_binding(channel_id=channel["id"], capability="search", name="x", upstream_model="y")
    assert combo.value.code == "unknown_combo"
    with pytest.raises(InvalidInput) as name:
        await _llm(store, channel, "has space", "up-a")
    assert name.value.code == "invalid_name"
    with pytest.raises(InvalidInput) as secret:
        await _llm(store, channel, "ok", "up-a", params={"api_key": "fake-leak-1234"})
    assert secret.value.code == "secret_field_not_allowed"
    with pytest.raises(InvalidInput) as fallback:
        await _llm(store, channel, "ok", "up-a", fallback_binding_id="nope")
    assert fallback.value.code == "invalid_fallback"
    assert await store.list_bindings() == []


@pytest.mark.asyncio
async def test_disabled_binding_cannot_be_the_system_default(store: ModelConfigStore) -> None:
    """系统默认必须是一条启用的绑定：否则名册里会出现「有启用的对话模型却没有启用的默认」。"""
    channel = await _channel(store)
    with pytest.raises(InvalidInput) as rejected:
        await _llm(store, channel, "off", "up-off", enabled=False, is_system_default=True)
    assert rejected.value.code == "system_default_disabled"

    off = await _llm(store, channel, "off", "up-off", enabled=False)
    with pytest.raises(InvalidInput) as rejected:
        await store.update_binding(off["id"], version=off["version"], patch={"is_system_default": True})
    assert rejected.value.code == "system_default_disabled"

    # 「启用 + 设为默认」放在同一次保存里是合法的（「保存后探活」就是探活通过后这么收尾）
    enabled = await store.update_binding(off["id"], version=off["version"], patch={"enabled": True, "is_system_default": True})
    assert enabled["enabled"] is True and enabled["is_system_default"] is True


@pytest.mark.asyncio
async def test_binding_cannot_be_enabled_under_a_disabled_channel(store: ModelConfigStore) -> None:
    """停用渠道 = 停用其下全部绑定：渠道停用期间不能再在其下新建启用的绑定，也不能把绑定重新启用。"""
    await _park_default(store)
    channel = await _channel(store, "ark")
    early = await _llm(store, channel, "early", "up-early")
    await store.update_channel(channel["id"], version=channel["version"], patch={"enabled": False})

    with pytest.raises(InvalidInput) as rejected:
        await _llm(store, channel, "on", "up-on")
    assert rejected.value.code == "channel_disabled"
    off = await _llm(store, channel, "off", "up-off", enabled=False)
    with pytest.raises(InvalidInput) as rejected:
        await store.update_binding(off["id"], version=off["version"], patch={"enabled": True})
    assert rejected.value.code == "channel_disabled"

    # 渠道停用前就启用的绑定不受牵连：改名这类无关编辑不拦（否则渠道一停这条绑定就改不动了），仍可停用
    renamed = await store.update_binding(early["id"], version=early["version"], patch={"name": "early-2"})
    assert renamed["enabled"] is True and renamed["name"] == "early-2"
    assert (await store.update_binding(early["id"], version=renamed["version"], patch={"enabled": False}))["enabled"] is False


@pytest.mark.asyncio
async def test_binding_under_a_disabled_channel_cannot_become_system_default(store: ModelConfigStore) -> None:
    """停用渠道下的绑定不进运行时名册：设为系统默认只会把旧默认摘掉、物化时整份拒绝。"""
    park = await _park_default(store)  # 默认位在别的渠道，否则先撞「系统默认不能停用」
    channel = await _channel(store, "ark")
    under = await _llm(store, channel, "under", "up-under")
    await store.update_channel(channel["id"], version=channel["version"], patch={"enabled": False}, config=_config())

    with pytest.raises(InvalidInput) as rejected:
        await store.update_binding(under["id"], version=under["version"], patch={"is_system_default": True}, config=_config())
    assert rejected.value.code == "channel_disabled"
    assert (await store.get_binding(park["id"]))["is_system_default"] is True, "旧默认不能被摘掉"

    # 渠道恢复后照常可以设为默认
    on = await store.update_channel(channel["id"], version=(await store.get_channel(channel["id"]))["version"], patch={"enabled": True}, config=_config())
    made = await store.update_binding(under["id"], version=under["version"], patch={"is_system_default": True}, config=_config())
    assert made["is_system_default"] is True and on["enabled"] is True


@pytest.mark.asyncio
async def test_fallback_must_be_same_capability_and_not_self(store: ModelConfigStore) -> None:
    channel = await _channel(store)
    a = await _llm(store, channel, "a", "up-a")
    b = await _llm(store, channel, "b", "up-b")
    with pytest.raises(InvalidInput) as self_ref:
        await store.update_binding(a["id"], version=a["version"], patch={"fallback_binding_id": a["id"]})
    assert self_ref.value.code == "invalid_fallback"
    ok = await store.update_binding(a["id"], version=a["version"], patch={"fallback_binding_id": b["id"]})
    assert ok["fallback_binding_id"] == b["id"]


@pytest.mark.asyncio
async def test_fallback_target_must_be_active(store: ModelConfigStore) -> None:
    """回退目标不生效（自身停用 / 所属渠道停用）时这条回退就是空配：写入口要拒，
    否则管理页显示「已配回退」而运行时根本不会切过去。"""
    channel = await _channel(store)
    a = await _llm(store, channel, "a", "up-a")
    off = await _llm(store, channel, "off", "up-off", enabled=False)

    with pytest.raises(Conflict) as rejected:
        await _llm(store, channel, "c", "up-c", fallback_binding_id=off["id"])
    assert rejected.value.code == "fallback_target_inactive" and rejected.value.status == 409
    assert rejected.value.details == {"fallback_binding_id": off["id"], "reason": "binding_disabled"}
    with pytest.raises(Conflict) as rejected:
        await store.update_binding(a["id"], version=a["version"], patch={"fallback_binding_id": off["id"]})
    assert rejected.value.code == "fallback_target_inactive"

    dead = await _channel(store, "dead")
    under = await _llm(store, dead, "under", "up-under")
    await store.update_channel(dead["id"], version=dead["version"], patch={"enabled": False}, config=_config())
    with pytest.raises(Conflict) as rejected:
        await store.update_binding(a["id"], version=a["version"], patch={"fallback_binding_id": under["id"]})
    assert rejected.value.code == "fallback_target_inactive"
    assert rejected.value.details["reason"] == "channel_disabled"

    # 目标恢复生效后照常可以挂上
    revived = await store.update_channel(dead["id"], version=(await store.get_channel(dead["id"]))["version"], patch={"enabled": True}, config=_config())
    assert revived["enabled"] is True
    ok = await store.update_binding(a["id"], version=(await store.get_binding(a["id"]))["version"], patch={"fallback_binding_id": under["id"]})
    assert ok["fallback_binding_id"] == under["id"]


@pytest.mark.asyncio
async def test_stale_fallback_does_not_block_unrelated_edits(store: ModelConfigStore) -> None:
    """存量脏数据（引用者当时不生效、目标后来被停用）不该把无关编辑拦死：物化层会出声提醒。"""
    await _park_default(store)
    channel = await _channel(store)
    a = await _llm(store, channel, "a", "up-a")
    b = await _llm(store, channel, "b", "up-b")
    await store.update_binding(a["id"], version=a["version"], patch={"fallback_binding_id": b["id"]})
    # 引用者先停用：此后它不再是「生效的引用者」，目标停用时既不会 409 也不会被顺手清掉引用
    await store.update_binding(a["id"], version=(await store.get_binding(a["id"]))["version"], patch={"enabled": False})
    await store.update_binding(b["id"], version=(await store.get_binding(b["id"]))["version"], patch={"enabled": False}, config=_config())
    assert (await store.get_binding(a["id"]))["fallback_binding_id"] == b["id"], "脏引用原样留着"

    renamed = await store.update_binding(a["id"], version=(await store.get_binding(a["id"]))["version"], patch={"name": "a2"})
    assert renamed["name"] == "a2" and renamed["fallback_binding_id"] == b["id"], "无关编辑照常放行"
    same = await store.update_binding(a["id"], version=renamed["version"], patch={"fallback_binding_id": b["id"]})
    assert same["fallback_binding_id"] == b["id"], "原样重提同一个回退目标不是「新挂上」，不拦"
    cleared = await store.update_binding(a["id"], version=same["version"], patch={"fallback_binding_id": None})
    assert cleared["fallback_binding_id"] is None


@pytest.mark.asyncio
async def test_image_video_slot_is_exclusive_across_channels(store: ModelConfigStore) -> None:
    """每个 provider 类一期只挂一个账号：同一槽位不能被两个渠道的启用绑定同时占用。"""
    qihu = await _channel(store, "360", protocol_family="qihu_unified", preset="qihu")
    openai = await _channel(store, "gateway", protocol_family="openai_compatible_image")
    await store.create_binding(channel_id=qihu["id"], capability="image", name="360 gpt", upstream_model="google/gemini-3.1-flash-image-preview", params={"provider": "gpt-image-2"})
    with pytest.raises(Conflict) as exc:
        await store.create_binding(channel_id=openai["id"], capability="image", name="gw gpt", upstream_model="openai/gpt-image-2", params={"provider": "gpt-image-2"})
    assert exc.value.code == "slot_taken"
    # 同一渠道内换槽位不受影响；视频的 seedance 与生图是不同能力，各算各的
    await store.create_binding(channel_id=openai["id"], capability="image", name="gw seed", upstream_model="x", params={"provider": "seedream"})
    await store.create_binding(channel_id=qihu["id"], capability="video", name="360 seedance", upstream_model="bytedance/seedance-2-0", params={"provider": "seedance"})


@pytest.mark.asyncio
async def test_disabled_channel_frees_the_provider_slot(store: ModelConfigStore) -> None:
    """渠道停用 = 其下绑定不生效（物化时跳过），所以不再占 provider 槽位：健康渠道可以接手同一槽位。"""
    qihu = await _channel(store, "360", protocol_family="qihu_unified", preset="qihu")
    openai = await _channel(store, "gateway", protocol_family="openai_compatible_image")
    old = await store.create_binding(channel_id=qihu["id"], capability="image", name="360 gpt", upstream_model="google/gemini-3.1-flash-image-preview", params={"provider": "gpt-image-2"})
    off = await store.update_channel(qihu["id"], version=qihu["version"], patch={"enabled": False})

    new = await store.create_binding(channel_id=openai["id"], capability="image", name="gw gpt", upstream_model="openai/gpt-image-2", params={"provider": "gpt-image-2"})
    assert new["enabled"] is True
    assert (await store.get_binding(old["id"]))["enabled"] is True, "派生语义：不动旧绑定的 enabled 位"

    # 渠道恢复后旧绑定又生效了：同一槽位两条启用绑定，再建第三条仍被拒
    await store.update_channel(qihu["id"], version=off["version"], patch={"enabled": True})
    with pytest.raises(Conflict) as exc:
        await store.create_binding(channel_id=openai["id"], capability="image", name="gw gpt 2", upstream_model="openai/gpt-image-2-2", params={"provider": "gpt-image-2"})
    assert exc.value.code == "slot_taken"


@pytest.mark.asyncio
async def test_restart_required_flag_follows_capability(store: ModelConfigStore) -> None:
    channel = await _channel(store)
    assert (await _llm(store, channel, "a", "up-a"))["restart_required"] is False
    qihu = await _channel(store, "360-media", protocol_family="qihu_unified", preset="qihu")
    video = await store.create_binding(channel_id=qihu["id"], capability="video", name="v", upstream_model="m", params={"provider": "seedance"})
    assert video["restart_required"] is True


@pytest.mark.asyncio
async def test_binding_update_optimistic_lock(store: ModelConfigStore) -> None:
    """两个管理员并发保存 → 第二个 409。"""
    channel = await _channel(store)
    binding = await _llm(store, channel, "a", "up-a")
    stale_version = binding["version"]
    first = await store.update_binding(binding["id"], version=stale_version, patch={"visible_to_users": True})
    assert first["version"] == stale_version + 1
    with pytest.raises(Conflict) as second:
        await store.update_binding(binding["id"], version=stale_version, patch={"params": {"max_tokens": 10}})
    assert second.value.code == "version_conflict" and second.value.status == 409
    assert (await store.get_binding(binding["id"]))["params"] == {}


@pytest.mark.asyncio
async def test_concurrent_saves_of_the_same_version_lose_no_update(store: ModelConfigStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """真并发：两个管理员都读到 version=N、各自保存——恰好一个成功、另一个 409，最终值是胜者的。

    用会合点把「两次读都发生在任何一次写之前」钉死：SQLite 的 SELECT 不持锁（pysqlite 只在 DML 前隐式 BEGIN），
    顺序执行撞不出丢更新，只有两个事务的读都先于对方的写才撞得出来。
    """
    channel = await _channel(store)
    binding = await _llm(store, channel, "a", "up-a")
    version = binding["version"]

    rendezvous = asyncio.Barrier(2)
    read_row = ModelConfigStore._binding

    async def read_then_rendezvous(self, session, binding_id):  # noqa: ANN001, ANN202 — 测试替身
        row = await read_row(session, binding_id)
        await rendezvous.wait()
        return row

    monkeypatch.setattr(ModelConfigStore, "_binding", read_then_rendezvous)
    results = await asyncio.gather(
        store.update_binding(binding["id"], version=version, patch={"params": {"max_tokens": 10}}),
        store.update_binding(binding["id"], version=version, patch={"params": {"max_tokens": 20}}),
        return_exceptions=True,
    )
    monkeypatch.undo()  # 收尾的读取不能再撞会合点（只剩一个参与者会永远等下去）
    winners = [result for result in results if isinstance(result, dict)]
    losers = [result for result in results if isinstance(result, Conflict)]
    assert len(winners) == 1 and len(losers) == 1, results
    assert losers[0].code == "version_conflict"
    final = await store.get_binding(binding["id"])
    assert final["params"] == winners[0]["params"] and final["version"] == version + 1


@pytest.mark.asyncio
async def test_reorder_touches_every_row_so_a_stale_edit_is_rejected(store: ModelConfigStore) -> None:
    """重排是写：每一行的 version / updated_by / updated_at 都要跟着走。

    不抬版本的话，另一位管理员拿着重排前的快照来 PATCH，乐观锁认不出「这行已经被别人动过」，
    会按旧顺序的心智模型静默改掉。
    """
    channel = await _channel(store)
    a = await _llm(store, channel, "a", "up-a")
    b = await _llm(store, channel, "b", "up-b")
    before = {a["id"]: a["version"], b["id"]: b["version"]}

    ordered = await store.reorder("llm", [b["id"], a["id"]])
    assert [(item["id"], item["priority"]) for item in ordered] == [(b["id"], 1), (a["id"], 2)]
    assert [(item["id"], item["version"]) for item in ordered] == [(b["id"], before[b["id"]] + 1), (a["id"], before[a["id"]] + 1)]
    assert all(item["updated_by"] == ADMIN and item["updated_at"] for item in ordered)

    with pytest.raises(Conflict) as stale:
        await store.update_binding(a["id"], version=before[a["id"]], patch={"visible_to_users": True})
    assert stale.value.code == "version_conflict"
    fresh = await store.update_binding(a["id"], version=before[a["id"]] + 1, patch={"visible_to_users": True})
    assert fresh["visible_to_users"] is True


class _PinnedSession:
    """把 store 的会话接到一个已经读过数据的会话上：模拟「读发生在别人提交之前、写发生在之后」。"""

    def __init__(self, session) -> None:  # noqa: ANN001 — 测试替身
        self._session = session

    def __call__(self) -> _PinnedSession:
        return self

    async def __aenter__(self):  # noqa: ANN204 — 测试替身
        return self._session

    async def __aexit__(self, *_exc) -> bool:  # noqa: ANN002 — 测试替身
        return False


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["channel", "credential", "credential_delete", "binding"])
async def test_a_write_on_a_stale_snapshot_is_rejected(store: ModelConfigStore, db, kind: str) -> None:
    """四个带 version 的写入口：手里那份快照已经过期时必须 409，且不能把别人的修改盖掉。

    过期快照要靠 ``stale_row`` 这个引用钉住：SQLAlchemy 的 identity map 在对象没有 Python 引用时会被回收
    （``InstanceState._cleanup``），不持有它，下一次 ``session.get`` 就重新查库、读到新版本，撞不出问题。
    """
    channel = await _channel(store)
    async with db() as stale_session:
        if kind == "channel":
            target = channel["id"]
            stale_row = await stale_session.get(ModelChannelRow, target)
            await store.update_channel(target, version=channel["version"], patch={"sort_order": 7})
            stale = ModelConfigStore(_PinnedSession(stale_session), actor="admin-b")
            assert stale_row.version == 1, "手里的快照还是别人修改之前的版本，Python 侧校验会放行"
            with pytest.raises(Conflict) as caught:
                await stale.update_channel(target, version=channel["version"], patch={"sort_order": 9})
            assert (await store.get_channel(target))["sort_order"] == 7
        elif kind in ("credential", "credential_delete"):
            credential = await store.add_credential(channel["id"], source="env", env_var="MC_TEST_KEY")
            target = credential["id"]
            stale_row = await stale_session.get(ModelChannelCredentialRow, target)
            await store.update_credential(channel["id"], target, version=credential["version"], label="theirs")
            stale = ModelConfigStore(_PinnedSession(stale_session), actor="admin-b")
            assert stale_row.version == 1, "手里的快照还是别人修改之前的版本，Python 侧校验会放行"
            with pytest.raises(Conflict) as caught:
                if kind == "credential":
                    await stale.update_credential(channel["id"], target, version=credential["version"], label="mine")
                else:
                    await stale.delete_credential(channel["id"], target, version=credential["version"])
            assert (await store.get_channel(channel["id"]))["credentials"][0]["label"] == "theirs"
        else:
            binding = await _llm(store, channel, "a", "up-a")
            target = binding["id"]
            stale_row = await stale_session.get(CapabilityBindingRow, target)
            await store.update_binding(target, version=binding["version"], patch={"params": {"max_tokens": 10}})
            stale = ModelConfigStore(_PinnedSession(stale_session), actor="admin-b")
            assert stale_row.version == 1, "手里的快照还是别人修改之前的版本，Python 侧校验会放行"
            with pytest.raises(Conflict) as caught:
                await stale.update_binding(target, version=binding["version"], patch={"params": {"max_tokens": 20}})
            assert (await store.get_binding(target))["params"] == {"max_tokens": 10}
        assert caught.value.code == "version_conflict"
        assert caught.value.details["current_version"] == 2, "库里已经抬到 2：拦住这次写入的是条件更新，不是 Python 侧比较"


@pytest.mark.asyncio
async def test_binding_update_validates_like_create(store: ModelConfigStore) -> None:
    channel = await _channel(store)
    a = await _llm(store, channel, "a", "up-a")
    b = await _llm(store, channel, "b", "up-b")
    with pytest.raises(InvalidInput) as secret:
        await store.update_binding(a["id"], version=a["version"], patch={"params": {"nested": {"password": "p-1234"}}})
    assert secret.value.code == "secret_field_not_allowed"
    with pytest.raises(Conflict) as model:
        await store.update_binding(a["id"], version=a["version"], patch={"upstream_model": "up-b"})
    assert model.value.code == "model_taken"
    with pytest.raises(InvalidInput) as priority:
        await store.update_binding(a["id"], version=a["version"], patch={"priority": 3})
    assert priority.value.code == "use_reorder"
    moved = await store.update_binding(a["id"], version=a["version"], patch={"params": {"max_tokens": 10}, "name": "renamed"})
    assert moved["params"] == {"max_tokens": 10} and moved["name"] == "renamed"
    assert b["name"] == "b"


@pytest.mark.asyncio
async def test_binding_patch_replaces_params_wholesale_so_cleared_fields_really_clear(store: ModelConfigStore) -> None:
    """PATCH 的 ``params`` 是整体替换而不是逐键合并：提交体里没有的键即清空。
    前端「留空的声明字段不进提交体」靠的就是这一点（否则已设置的参数永远清不掉）。"""
    channel = await _channel(store)
    binding = await _llm(store, channel, "a", "up-a", params={"display_name": "快速", "max_tokens": 100})

    cleared = await store.update_binding(binding["id"], version=binding["version"], patch={"params": {"max_tokens": 100}})

    assert cleared["params"] == {"max_tokens": 100}


@pytest.mark.asyncio
async def test_legacy_names_sharing_one_model_stay_editable(store: ModelConfigStore) -> None:
    """yaml 里两个注册名共用一个 model 是存量形态：seed 后两条都要能照常改名 / 改参数；
    但不许再新增同 model 的绑定，也不许把别的绑定改成这个 model（别名碰撞会让整组退出计费映射）。"""
    config = _config(models=[ModelConfig(name="m-on", use="u", model="up-shared"), ModelConfig(name="m-off", use="u", model="up-shared")])
    raw = {"models": [{"name": "m-on", "api_key": ""}, {"name": "m-off", "api_key": ""}]}
    await store.seed_if_needed(config=config, raw_yaml=raw)
    on, off = await store.list_bindings("llm")

    renamed = await store.update_binding(off["id"], version=off["version"], patch={"name": "m-renamed", "params": {"max_tokens": 7}})

    assert renamed["name"] == "m-renamed" and renamed["params"] == {"max_tokens": 7}
    other = await _channel(store, "other")
    with pytest.raises(Conflict) as taken:
        await _llm(store, other, "m-third", "up-shared")
    assert taken.value.code == "model_taken"
    spare = await _llm(store, other, "m-spare", "up-spare")
    with pytest.raises(Conflict) as taken:
        await store.update_binding(spare["id"], version=spare["version"], patch={"upstream_model": "up-shared"})
    assert taken.value.code == "model_taken"
    assert on["upstream_model"] == "up-shared"


@pytest.mark.asyncio
async def test_a_legacy_whitespace_upstream_model_stays_editable(store: ModelConfigStore) -> None:
    """360 智搜 / 360 网页分析曾把上游模型当显示标签（允许带空白）。订正成「必须是真实 id」之后，
    库里已有的带空白旧行不能被无关的 PATCH（停用 / 改参数）锁死；改成新的带空白值仍然要拒。"""
    channel = await _channel(store, "360 搜索", protocol_family="json_search", preset="qihu", base_url="https://api.360.cn/v1")
    async with get_session_factory()() as session:  # 写入口已不收带空白的值：直接改库造出存量行
        session.add(CapabilityBindingRow(id="legacy-1", channel_id=channel["id"], capability="search", name="360 智搜", upstream_model="360 智搜", priority=1, created_by=ADMIN, updated_by=ADMIN))
        await session.commit()
    legacy = await store.get_binding("legacy-1")

    disabled = await store.update_binding(legacy["id"], version=legacy["version"], patch={"enabled": False})
    assert disabled["enabled"] is False and disabled["upstream_model"] == "360 智搜"
    edited = await store.update_binding(legacy["id"], version=disabled["version"], patch={"params": {"count": 8}})
    assert edited["params"] == {"count": 8}
    with pytest.raises(InvalidInput) as blank:
        await store.update_binding(legacy["id"], version=edited["version"], patch={"upstream_model": "aiso pro"})
    assert blank.value.code == "invalid_upstream_model"
    fixed = await store.update_binding(legacy["id"], version=edited["version"], patch={"upstream_model": "aiso-pro"})
    assert fixed["upstream_model"] == "aiso-pro"
    with pytest.raises(InvalidInput) as fresh:
        await store.create_binding(channel_id=channel["id"], capability="search", name="新行", upstream_model="aiso max")
    assert fresh.value.code == "invalid_upstream_model"


@pytest.mark.asyncio
async def test_first_enabled_llm_binding_becomes_system_default(store: ModelConfigStore) -> None:
    """只要还有启用的对话模型，就恰好有一条系统默认：没有默认时第一条启用的绑定自动顶上。"""
    channel = await _channel(store)
    off = await _llm(store, channel, "off", "up-off", enabled=False)
    assert off["is_system_default"] is False, "停用的绑定不当默认"
    first = await _llm(store, channel, "a", "up-a")
    second = await _llm(store, channel, "b", "up-b")
    assert first["is_system_default"] is True and second["is_system_default"] is False
    assert [binding["name"] for binding in await store.list_bindings("llm") if binding["is_system_default"]] == ["a"]
    created = [row["changes"] for row in await store.list_audit() if row["action"] == "binding.create"]
    assert [change["is_system_default"][1] for change in created[::-1]] == [False, True, False], "审计记下「这条是作为系统默认建出来的」"


@pytest.mark.asyncio
async def test_enabling_the_only_llm_binding_makes_it_the_default(store: ModelConfigStore) -> None:
    """「保存后探活」流程：先按停用建出来，探活通过再启用——启用这一步同样要补上系统默认。"""
    channel = await _channel(store)
    off = await _llm(store, channel, "a", "up-a", enabled=False)
    assert off["is_system_default"] is False
    enabled = await store.update_binding(off["id"], version=off["version"], patch={"enabled": True}, config=_config())
    assert enabled["enabled"] is True and enabled["is_system_default"] is True
    later = await _llm(store, channel, "b", "up-b")
    assert later["is_system_default"] is False, "已有默认时后启用的不抢"


# ---------------------------------------------------------------------------
# 停用守卫
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_disable_referenced_model_is_rejected_with_reference_points(store: ModelConfigStore) -> None:
    await _park_default(store)
    channel = await _channel(store)
    binding = await _llm(store, channel, "m-a", "up-a")
    config = _config(mode_defaults={"flash": "m-a"}, summarization={"model_name": "m-a"})
    with pytest.raises(InvalidInput) as exc:
        await store.update_binding(binding["id"], version=binding["version"], patch={"enabled": False}, config=config)
    assert exc.value.code == "model_referenced" and exc.value.status == 422
    fields = sorted(ref["field"] for ref in exc.value.details["references"])
    assert fields == ["mode_defaults.flash", "summarization.model_name"]
    assert (await store.get_binding(binding["id"]))["enabled"] is True

    unreferenced = _config()
    disabled = await store.update_binding(binding["id"], version=binding["version"], patch={"enabled": False}, config=unreferenced)
    assert disabled["enabled"] is False


@pytest.mark.asyncio
async def test_renaming_a_referenced_llm_binding_is_rejected(store: ModelConfigStore) -> None:
    """停用有引用守卫，改名同样要有：名册里的注册名一变，``mode_defaults`` / ``title.model_name`` 等就悬空了。"""
    await _park_default(store)
    channel = await _channel(store)
    binding = await _llm(store, channel, "m-a", "up-a")
    config = _config(mode_defaults={"flash": "m-a"}, summarization={"model_name": "m-a"})
    with pytest.raises(InvalidInput) as exc:
        await store.update_binding(binding["id"], version=binding["version"], patch={"name": "m-renamed"}, config=config)
    assert exc.value.code == "model_referenced"
    assert sorted(ref["field"] for ref in exc.value.details["references"]) == ["mode_defaults.flash", "summarization.model_name"]
    assert "改名" in exc.value.message, "文案要说清楚拦的是改名，不是停用"
    assert (await store.get_binding(binding["id"]))["name"] == "m-a"

    renamed = await store.update_binding(binding["id"], version=binding["version"], patch={"name": "m-renamed"}, config=_config())
    assert renamed["name"] == "m-renamed"


@pytest.mark.asyncio
async def test_removing_a_mode_that_a_mode_default_relies_on_is_rejected(store: ModelConfigStore) -> None:
    """``validate_mode_defaults`` 要求档位默认模型属于该档：拿掉被默认引用的档位，等于让加载期校验失败。"""
    await _park_default(store)
    channel = await _channel(store)
    binding = await _llm(store, channel, "m-a", "up-a", params={"modes": ["flash", "standard"]})
    config = _config(mode_defaults={"flash": "m-a"})
    with pytest.raises(InvalidInput) as exc:
        await store.update_binding(binding["id"], version=binding["version"], patch={"params": {"modes": ["standard"]}}, config=config)
    assert exc.value.code == "mode_default_required"
    assert "flash" in exc.value.message
    assert (await store.get_binding(binding["id"]))["params"]["modes"] == ["flash", "standard"]

    kept = await store.update_binding(binding["id"], version=binding["version"], patch={"params": {"modes": ["flash"]}}, config=config)
    assert kept["params"]["modes"] == ["flash"], "留着被引用的档位、只拿掉别的，照常放行"


@pytest.mark.asyncio
async def test_system_default_cannot_be_disabled_while_it_is_the_default(store: ModelConfigStore) -> None:
    channel = await _channel(store)
    default = await _llm(store, channel, "m-a", "up-a", is_system_default=True)
    await _llm(store, channel, "m-b", "up-b")
    with pytest.raises(InvalidInput) as exc:
        await store.update_binding(default["id"], version=default["version"], patch={"enabled": False}, config=_config())
    assert exc.value.code == "system_default_required"
    # 先把默认改到另一条，再停用原默认
    other = (await store.list_bindings("llm"))[1]
    await store.update_binding(other["id"], version=other["version"], patch={"is_system_default": True})
    # 换默认会连带改掉原默认那一行（摘掉标记、version +1），所以要用重新读到的 version
    fresh = await store.get_binding(default["id"])
    assert fresh["is_system_default"] is False and fresh["version"] == default["version"] + 1
    done = await store.update_binding(default["id"], version=fresh["version"], patch={"enabled": False}, config=_config())
    assert done["enabled"] is False


@pytest.mark.asyncio
async def test_disabling_fallback_target_needs_confirmation(store: ModelConfigStore) -> None:
    channel = await _channel(store)
    a = await _llm(store, channel, "a", "up-a")
    b = await _llm(store, channel, "b", "up-b")
    a = await store.update_binding(a["id"], version=a["version"], patch={"fallback_binding_id": b["id"]})
    with pytest.raises(Conflict) as exc:
        await store.update_binding(b["id"], version=b["version"], patch={"enabled": False}, config=_config())
    assert exc.value.code == "fallback_in_use" and exc.value.status == 409
    assert exc.value.details["used_by"] == [a["id"]]
    done = await store.update_binding(b["id"], version=b["version"], patch={"enabled": False}, config=_config(), confirm_fallback=True)
    assert done["enabled"] is False
    assert (await store.get_binding(a["id"]))["fallback_binding_id"] is None


@pytest.mark.asyncio
async def test_fallback_referrer_under_a_disabled_channel_does_not_block(store: ModelConfigStore) -> None:
    """回退引用者按「是否生效」算：渠道已停用的那条不生效，不该把目标绑定的停用拦成 409。"""
    await _park_default(store)
    dead = await _channel(store, "dead")
    a = await _llm(store, dead, "a", "up-a")
    await store.update_channel(dead["id"], version=dead["version"], patch={"enabled": False}, config=_config())
    healthy = await _channel(store, "healthy")
    b = await _llm(store, healthy, "b", "up-b")
    await store.update_binding(a["id"], version=a["version"], patch={"fallback_binding_id": b["id"]}, config=_config())

    done = await store.update_binding(b["id"], version=b["version"], patch={"enabled": False}, config=_config())
    assert done["enabled"] is False
    assert (await store.get_binding(a["id"]))["fallback_binding_id"] == b["id"], "不生效的引用者不该被清掉回退设置"


@pytest.mark.asyncio
async def test_channel_disable_guards_referenced_llm_bindings(store: ModelConfigStore) -> None:
    await _park_default(store)  # 默认绑定位在别的渠道，否则先撞「系统默认不能停用」
    channel = await _channel(store)
    await _llm(store, channel, "m-a", "up-a")
    with pytest.raises(InvalidInput) as exc:
        await store.update_channel(channel["id"], version=channel["version"], patch={"enabled": False}, config=_config(memory={"model_name": "m-a"}))
    assert exc.value.code == "model_referenced"
    off = await store.update_channel(channel["id"], version=channel["version"], patch={"enabled": False}, config=_config(memory={"model_name": "m-b"}))
    assert off["enabled"] is False
    listed = next(binding for binding in await store.list_bindings("llm") if binding["name"] == "m-a")
    assert listed["channel_enabled"] is False and listed["enabled"] is True, "停用渠道不动绑定的 enabled 位"


# ---------------------------------------------------------------------------
# reorder
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reorder_two_phase_under_unique_constraint(store: ModelConfigStore) -> None:
    channel = await _channel(store)
    ids = [(await _llm(store, channel, f"m{i}", f"up{i}"))["id"] for i in range(5)]
    result = await store.reorder("llm", [ids[4], ids[0], ids[2], ids[1], ids[3]])
    assert [b["id"] for b in result] == [ids[4], ids[0], ids[2], ids[1], ids[3]]
    assert [b["priority"] for b in result] == [1, 2, 3, 4, 5]
    stored = sorted(await store.list_bindings("llm"), key=lambda b: b["priority"])
    assert [b["id"] for b in stored] == [ids[4], ids[0], ids[2], ids[1], ids[3]]
    with pytest.raises(InvalidInput) as exc:
        await store.reorder("llm", ids[:-1])
    assert exc.value.code == "reorder_set_mismatch"
    with pytest.raises(InvalidInput):
        await store.reorder("llm", ids[:-1] + ["nope"])


@pytest.mark.asyncio
async def test_reorder_is_per_capability(store: ModelConfigStore) -> None:
    channel = await _channel(store)
    await _llm(store, channel, "a", "up-a")
    ddg = await _channel(store, "ddg", protocol_family="ddg_search", preset="ddg")
    search = await store.create_binding(channel_id=ddg["id"], capability="search", name="ddg", upstream_model="ddg")
    await store.reorder("search", [search["id"]])
    assert (await store.list_bindings("llm"))[0]["priority"] == 1 and (await store.get_binding(search["id"]))["priority"] == 1


# ---------------------------------------------------------------------------
# 未定价
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_unpriced_bindings_follow_pricing_tables(store: ModelConfigStore) -> None:
    channel = await _channel(store)
    qihu = await _channel(store, "360-media", protocol_family="qihu_unified", preset="qihu")
    llm = await _llm(store, channel, "m-a", "up-a")
    video = await store.create_binding(channel_id=qihu["id"], capability="video", name="v", upstream_model="bytedance/seedance-2-0", params={"provider": "seedance"})
    assert {b["id"] for b in await store.unpriced_bindings()} == {llm["id"], video["id"]}
    assert (await store.get_binding(llm["id"]))["unpriced"] is True

    async with get_session_factory()() as session:
        session.add(ModelPricingRow(model_name="m-a", input_per_million=1, output_per_million=2))
        session.add(MediaPricingRow(provider="seedance", media_type="video", unit="per_kilo_token", unit_price=0.046))
        await session.commit()
    assert await store.unpriced_bindings() == []
    assert (await store.get_binding(video["id"]))["unpriced"] is False


@pytest.mark.asyncio
async def test_yaml_fallback_pricing_counts_as_priced(store: ModelConfigStore) -> None:
    channel = await _channel(store)
    await _llm(store, channel, "m-a", "up-a", params={"pricing": {"input_per_million": 1}})
    assert await store.unpriced_bindings() == [], "params.pricing 是启动兜底价，算已定价"


@pytest.mark.asyncio
async def test_a_free_binding_with_an_explicit_pricing_key_is_checked_against_the_pricing_tables(store: ModelConfigStore) -> None:
    """不进账本的组合（DuckDuckGo 搜索）本来没有价可查；管理员显式填了价目键，运行时就按这个键记账——管理页要跟着查它
    有没有价，不能按「免费」直接算已定价。"""
    ddg = await _channel(store, "ddg", protocol_family="ddg_search", preset="ddg")
    pinned = await store.create_binding(channel_id=ddg["id"], capability="search", name="ddg", upstream_model="ddg", params={"pricing_provider": "my_search_gateway"})
    await store.create_binding(channel_id=ddg["id"], capability="search", name="ddg-2", upstream_model="ddg-alt")

    assert {b["id"] for b in await store.unpriced_bindings()} == {pinned["id"]}, "免费的照旧不算未定价；显式填了价目键的按价目表查"

    async with get_session_factory()() as session:
        session.add(MediaPricingRow(provider="my_search_gateway", media_type="search", unit="per_request", unit_price=0.01))
        await session.commit()
    assert await store.unpriced_bindings() == []


# ---------------------------------------------------------------------------
# 审计
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_audit_rows_record_field_level_changes(store: ModelConfigStore, monkeypatch: pytest.MonkeyPatch) -> None:
    from deerflow.persistence.model_channel.model import ModelConfigAuditRow

    monkeypatch.setenv("MC_KEY", "fake-audit-key-7777")
    await _park_default(store)  # 默认绑定位在别的渠道，否则停用渠道先撞「系统默认不能停用」
    channel = await _channel(store, "360", preset="qihu")
    await store.add_credential(channel["id"], source="env", env_var="MC_KEY")
    binding = await _llm(store, channel, "a", "up-a")
    await store.update_channel(channel["id"], version=channel["version"], patch={"enabled": False})
    rows = [row for row in await _rows(ModelConfigAuditRow) if row.channel_id == channel["id"]]
    actions = [row.action for row in rows]
    assert actions == ["channel.create", "credential.create", "binding.create", "channel.disable"]
    channel_create = rows[0]
    assert channel_create.actor == ADMIN and channel_create.object_type == "channel" and channel_create.channel_id == channel["id"]
    assert channel_create.changes_json["name"] == [None, "360"]
    cred_row = rows[1]
    assert cred_row.changes_json["env_var"] == [None, "MC_KEY"]
    assert cred_row.changes_json["secret_last4"] == [None, "****7777"], "密钥字段只记掩码 + 末四位"
    disable = next(row for row in rows if row.action == "channel.disable")
    assert disable.changes_json["enabled"] == [True, False]
    dumped = str([row.to_dict() for row in rows])
    assert "fake-audit-key" not in dumped and binding["id"] in dumped


@pytest.mark.asyncio
async def test_audit_never_holds_plaintext_or_ciphertext(store: ModelConfigStore, master_key: str) -> None:
    from deerflow.persistence.model_channel.model import ModelConfigAuditRow

    secret = "sk-live-" + pysecrets.token_hex(10)
    channel = await _channel(store)
    await store.add_credential(channel["id"], source="encrypted", secret=secret)
    (cred_row,) = await _rows(ModelChannelCredentialRow)
    rows = await _rows(ModelConfigAuditRow)
    dumped = str([row.to_dict() for row in rows])
    assert secret not in dumped and cred_row.secret_enc not in dumped


# ---------------------------------------------------------------------------
# registry summary
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_registry_summary(store: ModelConfigStore) -> None:
    assert await store.registry_version() == 0
    channel = await _channel(store)
    await _llm(store, channel, "a", "up-a")
    summary = await store.registry_summary()
    assert summary["registry_version"] == 2
    assert summary["seeded"] is False
    assert summary["counts"] == {"channels": 1, "credentials": 0, "bindings": 1}
    assert [b["id"] for b in summary["unpriced_bindings"]] == [(await store.list_bindings("llm"))[0]["id"]]


def test_reference_is_importable_and_hashable() -> None:
    ref = ModelReference("mode_defaults.flash", "m", "x")
    assert ref.as_dict()["field"] == "mode_defaults.flash"
