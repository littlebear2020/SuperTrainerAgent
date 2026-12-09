"""model-config 批次 1b：库 → 运行时名册的物化（``materialize.py``）。

对应计划验证清单的「materialize：同名 / 追加新条目 / 系统默认强制 index 0 / 别名保留 / name-model
唯一校验」「models[0] 排序守卫」「键集合守卫」，以及生图 / 生视频折进 ``VideoGenConfig``。

测试里的密钥值都是现场生成的占位串。
"""

from __future__ import annotations

import secrets as pysecrets
import traceback

import pytest
import pytest_asyncio
import sqlalchemy as sa

from app.gateway.model_config.materialize import SLOT_FIELDS, RegistryBuildError, apply_video_gen, build_registry_snapshot
from app.gateway.model_config.refs import find_model_references, referenced_model_names
from app.gateway.model_config.schemas import IMAGE_PROVIDER_SLOTS, VIDEO_PROVIDER_SLOTS
from app.gateway.model_config.store import ModelConfigStore
from app.gateway.video_gen.config import VideoGenConfig
from app.gateway.video_gen.providers.registry import ProviderRegistry
from deerflow.config.app_config import AppConfig
from deerflow.config.model_config import ModelConfig
from deerflow.persistence.engine import close_engine, get_session_factory, init_engine

_VIDEO_GEN = {
    "enabled": True,
    "ai_image_provider": "gpt-image-2",
    "qihu_api_key": "yaml-qihu-key",
    "qihu_base_url": "https://yaml-360.example",
    "ark_api_key": "yaml-ark-key",
    "ark_base_url": "https://yaml-ark.example/api/v3",
}


@pytest_asyncio.fixture()
async def db(tmp_path):
    await init_engine("sqlite", url=f"sqlite+aiosqlite:///{tmp_path / 'materialize.db'}", sqlite_dir=str(tmp_path))
    try:
        yield get_session_factory()
    finally:
        await close_engine()


@pytest.fixture(autouse=True)
def yaml_key_env(monkeypatch: pytest.MonkeyPatch) -> str:
    """测试 yaml 里的 ``$QIHU_TEST_KEY``：``AppConfig.resolve_env_variables`` 要求变量必须存在。"""
    value = "sk-yaml-" + pysecrets.token_hex(8)
    monkeypatch.setenv("QIHU_TEST_KEY", value)
    return value


@pytest.fixture()
def store(db) -> ModelConfigStore:
    return ModelConfigStore(db, actor="admin-1")


def _model(name: str, model: str, *, use: str = "deerflow.models.patched_openai:PatchedChatOpenAI", key: str = "$QIHU_TEST_KEY", endpoint_key: str = "base_url", endpoint: str | None = "https://api.360.cn/v1", **extra) -> dict:
    entry = {"name": name, "use": use, "model": model, "api_key": key, **extra}
    if endpoint_key:
        entry[endpoint_key] = endpoint
    return entry


def _config(raw: dict) -> AppConfig:
    """照 ``AppConfig.from_file`` 的口径把原始 yaml 解析成 AppConfig（``$VAR`` 在此被解析成真值）。"""
    return AppConfig.model_validate(AppConfig.resolve_env_variables({"sandbox": {"use": "local"}, **raw}))


async def _seeded(store: ModelConfigStore, raw: dict) -> AppConfig:
    config = _config(raw)
    await store.seed_if_needed(config=config, raw_yaml=raw)
    return config


async def _raw(sql: str) -> None:
    """绕过 store 的写入口直接改行：用来造出「写入口本就拦住」的脏数据。"""
    async with get_session_factory()() as session:
        await session.execute(sa.text(sql))
        await session.commit()


def _names(snapshot) -> list[str]:
    return [model.name for model in snapshot.models]


def _by_name(snapshot) -> dict[str, ModelConfig]:
    return {model.name: model for model in snapshot.models}


# ---------------------------------------------------------------------------
# 对话模型名册
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_seeded_roster_materializes_back_into_the_yaml_roster(store: ModelConfigStore, yaml_key_env: str) -> None:
    """迁移零行为变化：seed 进去的名册物化回来，与 yaml 加载出来的名册同序、同键、同值。"""
    raw = {
        "models": [
            _model("m-a", "up-a", modes=["flash"], max_tokens=100),
            _model("m-b", "up-b"),
            _model("m-c", "up-c", use="deerflow.models.patched_deepseek:PatchedChatDeepSeek", endpoint_key="api_base", endpoint=None),
        ]
    }
    config = await _seeded(store, raw)

    snapshot = await build_registry_snapshot(get_session_factory(), config)

    assert _names(snapshot) == ["m-a", "m-b", "m-c"], "名册顺序 = yaml 顺序"
    assert snapshot.version > 0
    for built, original in zip(snapshot.models, config.models, strict=True):
        # 端点键统一成 base_url：yaml 里 deepseek 用的 api_base 落在渠道端点上
        assert set(built.model_dump()) - {"base_url"} == set(original.model_dump()) - {"api_base", "base_url"}
        assert (built.model, built.use, built.modes) == (original.model, original.use, original.modes)
        assert built.api_key == yaml_key_env
    assert snapshot.models[0].base_url == "https://api.360.cn/v1"
    assert snapshot.models[0].max_tokens == 100
    assert snapshot.models[2].model_dump(exclude_none=True).get("base_url") is None, "yaml 没写端点的，物化后也不带端点"


@pytest.mark.asyncio
async def test_system_default_is_pinned_to_index_zero_even_when_another_channel_sorts_first(store: ModelConfigStore) -> None:
    config = await _seeded(store, {"models": [_model("m-a", "up-a"), _model("m-b", "up-b")]})
    other = await store.create_channel(name="aaa", protocol_family="openai_chat", sort_order=-5)
    await store.add_credential(other["id"], source="env", env_var="QIHU_TEST_KEY")
    late = await store.create_binding(channel_id=other["id"], capability="llm", name="m-zzz", upstream_model="up-zzz")

    snapshot = await build_registry_snapshot(get_session_factory(), config)
    assert _names(snapshot) == ["m-a", "m-b", "m-zzz"], "系统默认在前，其余按绑定优先级；渠道的排序不参与"

    made = await store.update_binding(late["id"], version=late["version"], patch={"is_system_default": True})
    assert made["is_system_default"] is True
    snapshot = await build_registry_snapshot(get_session_factory(), config)
    assert _names(snapshot) == ["m-zzz", "m-a", "m-b"], "换默认后新默认仍恒在 index 0"


@pytest.mark.asyncio
async def test_new_binding_joins_and_a_disabled_one_drops_out(store: ModelConfigStore) -> None:
    config = await _seeded(store, {"models": [_model("m-a", "up-a"), _model("m-b", "up-b")]})
    channels = await store.list_channels()
    await store.create_binding(channel_id=channels[0]["id"], capability="llm", name="m-new", upstream_model="up-new", params={"modes": ["ultra"]})
    second = (await store.list_bindings("llm"))[1]
    await store.update_binding(second["id"], version=second["version"], patch={"enabled": False})

    snapshot = await build_registry_snapshot(get_session_factory(), config)

    assert _names(snapshot) == ["m-a", "m-new"], "停用的绑定不进名册"
    assert snapshot.models[1].modes == ["ultra"]


@pytest.mark.asyncio
async def test_channel_disable_and_restore_switch_its_bindings_in_and_out_of_the_roster(store: ModelConfigStore) -> None:
    """派生语义：渠道停用 = 其下绑定不生效（不进名册、只提醒），恢复后原样回来；绑定的 enabled 位始终不动。"""
    config = await _seeded(store, {"models": [_model("m-a", "up-a"), _model("m-b", "up-b")]})
    other = await store.create_channel(name="other", protocol_family="openai_chat")
    await store.add_credential(other["id"], source="env", env_var="QIHU_TEST_KEY")
    late = await store.create_binding(channel_id=other["id"], capability="llm", name="m-zzz", upstream_model="up-zzz")

    off = await store.update_channel(other["id"], version=other["version"], patch={"enabled": False}, config=config)
    snapshot = await build_registry_snapshot(get_session_factory(), config)
    assert _names(snapshot) == ["m-a", "m-b"], "停用渠道下的绑定不进名册"
    assert any("m-zzz" in warning and "所属渠道已停用" in warning for warning in snapshot.warnings)
    assert (await store.get_binding(late["id"]))["enabled"] is True, "渠道停用不动绑定的 enabled 位"

    await store.update_channel(other["id"], version=off["version"], patch={"enabled": True}, config=config)
    snapshot = await build_registry_snapshot(get_session_factory(), config)
    assert _names(snapshot) == ["m-a", "m-b", "m-zzz"], "渠道恢复后绑定原样回来"


@pytest.mark.asyncio
async def test_registration_name_and_provider_model_are_both_kept(store: ModelConfigStore) -> None:
    config = await _seeded(store, {"models": [_model("m-alias", "vendor/model-id")]})

    snapshot = await build_registry_snapshot(get_session_factory(), config)

    assert (snapshot.models[0].name, snapshot.models[0].model) == ("m-alias", "vendor/model-id"), "计费别名靠 name 与 model 两个值"


@pytest.mark.asyncio
async def test_never_seeded_database_is_a_build_failure(db, yaml_key_env: str) -> None:
    """库从没导入过名册：空名册会让 ``models[0]`` 直接炸，必须整体拒绝、继续服务 yaml 基线。"""
    config = _config({"models": [_model("m-a", "up-a")]})

    with pytest.raises(RegistryBuildError) as exc:
        await build_registry_snapshot(db, config)

    assert exc.value.code == "not_seeded"


@pytest.mark.asyncio
async def test_enabled_roster_without_a_system_default_is_a_build_failure(store: ModelConfigStore) -> None:
    config = await _seeded(store, {"models": [_model("m-a", "up-a"), _model("m-b", "up-b")]})
    await _raw("UPDATE capability_bindings SET is_system_default = 0")

    with pytest.raises(RegistryBuildError) as exc:
        await build_registry_snapshot(get_session_factory(), config)

    assert exc.value.code == "system_default_missing"


@pytest.mark.asyncio
async def test_two_enabled_bindings_cannot_share_a_registration_name(store: ModelConfigStore) -> None:
    config = await _seeded(store, {"models": [_model("m-a", "up-a"), _model("m-b", "up-b")]})
    await _raw("UPDATE capability_bindings SET name = 'm-a' WHERE name = 'm-b'")

    with pytest.raises(RegistryBuildError) as exc:
        await build_registry_snapshot(get_session_factory(), config)

    assert exc.value.code == "duplicate_name"


@pytest.mark.asyncio
async def test_legacy_names_sharing_one_provider_model_build_with_a_warning(store: ModelConfigStore) -> None:
    """yaml 里本来就有两个注册名共用一个 model（思考开 / 关）：照常物化，但提醒别名碰撞的计费后果。"""
    config = await _seeded(store, {"models": [_model("m-on", "up-shared"), _model("m-off", "up-shared", thinking={"type": "disabled"})]})

    snapshot = await build_registry_snapshot(get_session_factory(), config)

    assert _names(snapshot) == ["m-on", "m-off"]
    assert any("up-shared" in warning for warning in snapshot.warnings), "同一 model 挂两个注册名时这一组退出计费别名映射，要提醒"


@pytest.mark.asyncio
async def test_mode_default_pointing_at_an_absent_or_wrong_mode_model_is_a_build_failure(store: ModelConfigStore) -> None:
    """``mode_defaults`` 的加载期校验在 overlay 路径上不会重跑，物化时补上：与 yaml 行为等价（不成立即拒绝）。"""
    raw = {"models": [_model("m-a", "up-a", modes=["flash"]), _model("m-b", "up-b", modes=["standard", "ultra"])], "mode_defaults": {"flash": "m-a", "standard": "m-b"}}
    config = await _seeded(store, raw)

    assert _names(await build_registry_snapshot(get_session_factory(), config)) == ["m-a", "m-b"]

    await _raw("UPDATE capability_bindings SET enabled = 0 WHERE name = 'm-b'")
    with pytest.raises(RegistryBuildError) as exc:
        await build_registry_snapshot(get_session_factory(), config)
    assert (exc.value.code, "m-b" in str(exc.value)) == ("mode_default_missing", True)

    await _raw("UPDATE capability_bindings SET enabled = 1, params_json = json_set(params_json, '$.modes', json('[\"flash\"]')) WHERE name = 'm-b'")
    with pytest.raises(RegistryBuildError) as exc:
        await build_registry_snapshot(get_session_factory(), config)
    assert exc.value.code == "mode_default_mode_missing"


@pytest.mark.asyncio
async def test_other_dangling_references_only_warn(store: ModelConfigStore) -> None:
    """其余引用点在 yaml 下也是「加载不拦、用到才报」：物化保持同样的口径，只提醒。"""
    config = await _seeded(store, {"models": [_model("m-a", "up-a")], "title": {"model_name": "ghost-model"}})

    snapshot = await build_registry_snapshot(get_session_factory(), config)

    assert _names(snapshot) == ["m-a"]
    assert any("ghost-model" in warning and "title.model_name" in warning for warning in snapshot.warnings)


# ---------------------------------------------------------------------------
# 凭据与端点
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_channel_without_a_credential_falls_back_to_the_yaml_entry(store: ModelConfigStore) -> None:
    """yaml 里直接写明文 key 的模型：seed 不复制密钥，物化回退到 yaml 值，升级后不至于掉出可用名册。"""
    literal = "sk-literal-" + pysecrets.token_hex(8)
    config = await _seeded(store, {"models": [_model("m-lit", "up-lit", key=literal), _model("m-b", "up-b")]})

    snapshot = await build_registry_snapshot(get_session_factory(), config)

    assert _by_name(snapshot)["m-lit"].api_key == literal
    assert _by_name(snapshot)["m-b"].api_key != literal


@pytest.mark.asyncio
async def test_new_binding_on_a_channel_without_any_credential_is_skipped_with_a_warning(store: ModelConfigStore) -> None:
    config = await _seeded(store, {"models": [_model("m-a", "up-a")]})
    bare = await store.create_channel(name="bare", protocol_family="openai_chat")
    await store.create_binding(channel_id=bare["id"], capability="llm", name="m-bare", upstream_model="up-bare")

    snapshot = await build_registry_snapshot(get_session_factory(), config)

    assert _names(snapshot) == ["m-a"], "解析不出密钥的绑定不进名册，不拖垮其余模型"
    assert any("m-bare" in warning and "凭据" in warning for warning in snapshot.warnings), "跳过了要留提醒，否则管理页上看不出它为什么没生效"


@pytest.mark.asyncio
async def test_a_system_default_without_a_usable_secret_is_a_build_failure(store: ModelConfigStore) -> None:
    config = await _seeded(store, {"models": [_model("m-a", "up-a")]})
    bare = await store.create_channel(name="bare", protocol_family="openai_chat")
    binding = await store.create_binding(channel_id=bare["id"], capability="llm", name="m-bare", upstream_model="up-bare")
    await store.update_binding(binding["id"], version=binding["version"], patch={"is_system_default": True})

    with pytest.raises(RegistryBuildError) as exc:
        await build_registry_snapshot(get_session_factory(), config)

    assert exc.value.code == "system_default_unusable"


@pytest.mark.asyncio
async def test_binding_level_endpoint_overrides_the_channel_endpoint(store: ModelConfigStore) -> None:
    config = await _seeded(store, {"models": [_model("m-a", "up-a"), _model("m-b", "up-b")]})
    second = (await store.list_bindings("llm"))[1]
    await store.update_binding(second["id"], version=second["version"], patch={"params": {**second["params"], "base_url": "https://proxy.example/v1"}})

    snapshot = await build_registry_snapshot(get_session_factory(), config)

    assert _by_name(snapshot)["m-b"].base_url == "https://proxy.example/v1"
    assert _by_name(snapshot)["m-a"].base_url == "https://api.360.cn/v1"


@pytest.mark.asyncio
async def test_an_endpoint_written_as_api_base_in_the_binding_params_is_normalized_too(store: ModelConfigStore) -> None:
    """端点在 yaml 名册里就有两种写法（``_ENDPOINT_KEYS``）。绑定参数里写成 ``api_base`` 的也要取出来当端点：
    留在参数里的 ``api_base`` 会和补进去的 ``base_url`` 一起上 provider 构造函数，走哪个取决于 provider 吃哪个键。"""
    config = await _seeded(store, {"models": [_model("m-a", "up-a"), _model("m-b", "up-b"), _model("m-c", "up-c")]})
    second, third = (await store.list_bindings("llm"))[1:3]
    await store.update_binding(second["id"], version=second["version"], patch={"params": {**second["params"], "api_base": "https://proxy.example/v1"}})
    await store.update_binding(third["id"], version=third["version"], patch={"params": {**third["params"], "api_base": "https://ignored.example/v1", "base_url": "https://explicit.example/v1"}})

    snapshot = await build_registry_snapshot(get_session_factory(), config)

    assert _by_name(snapshot)["m-b"].base_url == "https://proxy.example/v1", "api_base 写的端点被采纳"
    assert "api_base" not in _by_name(snapshot)["m-b"].model_dump(), "不再与 base_url 并存"
    assert _by_name(snapshot)["m-c"].base_url == "https://explicit.example/v1", "两个都写时 base_url 优先"
    assert "api_base" not in _by_name(snapshot)["m-c"].model_dump()


@pytest.mark.asyncio
async def test_an_invalid_entry_names_its_bad_fields_without_chaining_the_raw_validation_error(store: ModelConfigStore, yaml_key_env: str) -> None:
    """pydantic 的 ValidationError 连着输入字典（里面有 ``api_key``）：不挂在异常链上，免得哪天有人用 ``exc_info``
    记它时把密钥写进日志。管理员要看的「哪个字段不合法」写进消息本身。"""
    config = await _seeded(store, {"models": [_model("m-a", "up-a")]})
    binding = (await store.list_bindings("llm"))[0]
    # 绕过写入口造出一条物化后不合法的参数：档位里有个不存在的值
    await _raw(f"""UPDATE capability_bindings SET params_json = '{{"modes": ["not-a-mode"]}}' WHERE id = '{binding["id"]}'""")

    with pytest.raises(RegistryBuildError) as exc:
        await build_registry_snapshot(get_session_factory(), config)

    assert exc.value.code == "invalid_entry"
    assert "modes" in str(exc.value), "哪一行不合法要能从消息里看出来"
    assert (exc.value.__cause__, exc.value.__suppress_context__) == (None, True), "原始异常不挂在链上"
    rendered = "".join(traceback.format_exception(exc.value))
    assert "not-a-mode" not in rendered and yaml_key_env not in rendered, "输入值与密钥都不进异常的文本"


@pytest.mark.asyncio
async def test_encrypted_credential_that_no_longer_decrypts_skips_the_binding(store: ModelConfigStore, monkeypatch: pytest.MonkeyPatch) -> None:
    config = await _seeded(store, {"models": [_model("m-a", "up-a"), _model("m-b", "up-b", endpoint="https://other.example/v1")]})
    monkeypatch.setenv("CREDENTIAL_ENCRYPTION_KEY", pysecrets.token_hex(32))
    secret_value = "sk-enc-" + pysecrets.token_hex(8)
    other = next(channel for channel in await store.list_channels() if channel["base_url"] == "https://other.example/v1")
    await store.add_credential(other["id"], source="encrypted", secret=secret_value)
    monkeypatch.setenv("CREDENTIAL_ENCRYPTION_KEY", pysecrets.token_hex(32))  # 主密钥被换掉

    snapshot = await build_registry_snapshot(get_session_factory(), config)

    assert _names(snapshot) == ["m-a"]
    assert any("m-b" in warning for warning in snapshot.warnings)
    assert any("m-b" in warning and "无法解密" in warning for warning in snapshot.warnings), "有凭据但解不开是故障，不回落到 yaml 的 key"
    assert all(secret_value not in warning for warning in snapshot.warnings), "提醒里不出现密钥值"


@pytest.mark.asyncio
async def test_fallback_map_follows_enabled_bindings_only(store: ModelConfigStore) -> None:
    config = await _seeded(store, {"models": [_model("m-a", "up-a"), _model("m-b", "up-b")]})
    first, second = (await store.list_bindings("llm"))[:2]
    await store.update_binding(first["id"], version=first["version"], patch={"fallback_binding_id": second["id"]})

    snapshot = await build_registry_snapshot(get_session_factory(), config)
    assert dict(snapshot.fallbacks) == {"m-a": "m-b"}

    await store.update_binding(second["id"], version=(await store.get_binding(second["id"]))["version"], patch={"enabled": False}, confirm_fallback=True)
    snapshot = await build_registry_snapshot(get_session_factory(), config)
    assert dict(snapshot.fallbacks) == {}, "回退目标停用后，指向它的回退一并失效"


@pytest.mark.asyncio
async def test_a_fallback_into_another_tool_wire_family_is_dropped_with_a_warning(store: ModelConfigStore) -> None:
    """回退是把主模型 ``bind_tools`` 转好的参数原样交给回退模型：OpenAI 形态 ↔ Anthropic 形态互转不了。
    这种回退不进快照（运行时也就不会包），并在管理页提醒，而不是让管理员以为配上了。"""
    config = await _seeded(
        store,
        {
            "models": [
                _model("m-a", "up-a", use="deerflow.models.patched_openai:PatchedChatOpenAI"),
                _model("m-b", "up-b", use="deerflow.models.claude_provider:ClaudeChatModel"),
            ]
        },
    )
    by_name = {binding["name"]: binding for binding in await store.list_bindings("llm")}
    await store.update_binding(by_name["m-a"]["id"], version=by_name["m-a"]["version"], patch={"fallback_binding_id": by_name["m-b"]["id"]})

    snapshot = await build_registry_snapshot(get_session_factory(), config)

    assert dict(snapshot.fallbacks) == {}, "工具线上形态不同的回退不启用"
    assert any("m-a" in warning and "m-b" in warning for warning in snapshot.warnings), "提醒里点名是哪两条"


@pytest.mark.asyncio
async def test_fallback_to_a_disabled_target_is_dropped_with_a_warning(store: ModelConfigStore) -> None:
    """存量脏数据：目标停用时这条回退是空配——不进快照，但必须出声，否则管理页显示「已配回退」而运行时不会切。"""
    config = await _seeded(store, {"models": [_model("m-a", "up-a"), _model("m-b", "up-b")]})
    by_name = {binding["name"]: binding for binding in await store.list_bindings("llm")}
    await store.update_binding(by_name["m-a"]["id"], version=by_name["m-a"]["version"], patch={"fallback_binding_id": by_name["m-b"]["id"]})
    # 绕过写入口把目标停用：写入口会 409（未确认）或清掉引用（确认后），造不出这种存量脏数据
    await _raw(f"UPDATE capability_bindings SET enabled = 0 WHERE id = '{by_name['m-b']['id']}'")

    snapshot = await build_registry_snapshot(get_session_factory(), config)

    assert dict(snapshot.fallbacks) == {}
    assert any("m-a" in warning and "m-b" in warning and "已停用" in warning and "未生效" in warning for warning in snapshot.warnings), snapshot.warnings


@pytest.mark.asyncio
async def test_fallback_to_a_target_under_a_disabled_channel_is_dropped_with_a_warning(store: ModelConfigStore) -> None:
    """目标绑定行仍 enabled，但所属渠道停用 → 物化时整条跳过，回退同样不生效，要出声。"""
    config = await _seeded(store, {"models": [_model("m-a", "up-a"), _model("m-b", "up-b", endpoint="https://other.example/v1")]})
    by_name = {binding["name"]: binding for binding in await store.list_bindings("llm")}
    await store.update_binding(by_name["m-a"]["id"], version=by_name["m-a"]["version"], patch={"fallback_binding_id": by_name["m-b"]["id"]})
    await _raw("UPDATE model_channels SET enabled = 0 WHERE base_url = 'https://other.example/v1'")

    snapshot = await build_registry_snapshot(get_session_factory(), config)

    assert dict(snapshot.fallbacks) == {}
    assert any("m-a" in warning and "m-b" in warning and "所属渠道已停用" in warning and "未生效" in warning for warning in snapshot.warnings), snapshot.warnings


@pytest.mark.asyncio
async def test_fallback_to_a_target_whose_credential_cannot_be_resolved_is_dropped_with_a_warning(store: ModelConfigStore) -> None:
    """目标凭据解不出来（env 被 unset / 主密钥换过）→ 目标不进名册，回退不生效，要出声。"""
    config = await _seeded(store, {"models": [_model("m-a", "up-a"), _model("m-b", "up-b", endpoint="https://other.example/v1")]})
    by_name = {binding["name"]: binding for binding in await store.list_bindings("llm")}
    await store.update_binding(by_name["m-a"]["id"], version=by_name["m-a"]["version"], patch={"fallback_binding_id": by_name["m-b"]["id"]})
    # 渠道有 active 凭据但环境变量没了：这是故障，不回落 yaml 的 key
    await _raw(f"UPDATE model_channel_credentials SET env_var = 'MC_UNSET_KEY' WHERE channel_id = '{by_name['m-b']['channel_id']}'")

    snapshot = await build_registry_snapshot(get_session_factory(), config)

    assert dict(snapshot.fallbacks) == {}
    assert any("m-a" in warning and "m-b" in warning and "MC_UNSET_KEY" in warning and "未生效" in warning for warning in snapshot.warnings), snapshot.warnings


@pytest.mark.asyncio
async def test_fallback_of_a_referrer_that_is_not_in_the_roster_is_not_reported(store: ModelConfigStore) -> None:
    """引用者自己没进名册时不再单独报回退：它自己的「未进运行时名册」提醒已经说明了原因。"""
    config = await _seeded(store, {"models": [_model("m-a", "up-a"), _model("m-b", "up-b", endpoint="https://other.example/v1")]})
    by_name = {binding["name"]: binding for binding in await store.list_bindings("llm")}
    await store.update_binding(by_name["m-b"]["id"], version=by_name["m-b"]["version"], patch={"fallback_binding_id": by_name["m-a"]["id"]})
    await _raw("UPDATE model_channels SET enabled = 0 WHERE base_url = 'https://other.example/v1'")

    snapshot = await build_registry_snapshot(get_session_factory(), config)

    assert dict(snapshot.fallbacks) == {}
    assert any("m-b" in warning and "未进运行时名册" in warning for warning in snapshot.warnings), snapshot.warnings
    assert not any("回退目标" in warning for warning in snapshot.warnings), snapshot.warnings


@pytest.mark.asyncio
async def test_no_management_metadata_leaks_into_model_config(store: ModelConfigStore) -> None:
    """``ModelConfig`` 是 ``extra="allow"``：没被 ``create_chat_model`` 排除的键都会进 provider 构造函数、上 wire。"""
    config = await _seeded(store, {"models": [_model("m-a", "up-a", max_tokens=100), _model("m-b", "up-b")]})

    snapshot = await build_registry_snapshot(get_session_factory(), config)

    bindings = {binding["name"]: binding for binding in await store.list_bindings("llm")}
    management_keys = {"channel_id", "binding_id", "probe_status", "priority", "visible_to_users", "is_system_default", "fallback_binding_id", "upstream_model", "restart_required", "unpriced", "version"}
    for model in snapshot.models:
        extra = set(model.model_dump()) - set(ModelConfig.model_fields) - {"api_key", "base_url"}
        assert extra <= set(bindings[model.name]["params"]), f"{model.name} 多出了绑定参数之外的键：{extra - set(bindings[model.name]['params'])}"
        assert not management_keys & set(model.model_dump()), f"{model.name} 混进了管理元数据"
    assert _by_name(snapshot)["m-a"].max_tokens == 100, "绑定参数原样进 provider 构造参数"


def test_referenced_model_names_groups_every_reference_by_target() -> None:
    config = _config({"models": [_model("m-a", "up-a", modes=["flash"])], "mode_defaults": {"flash": "m-a"}, "title": {"model_name": "m-a"}, "summarization": {"model_name": "ghost"}})

    grouped = referenced_model_names(config)

    assert {ref.field for ref in grouped["m-a"]} == {"mode_defaults.flash", "title.model_name"}
    assert [ref.field for ref in grouped["ghost"]] == ["summarization.model_name"]
    assert [ref.field for ref in find_model_references("m-a", config)] == ["mode_defaults.flash", "title.model_name"], "按名字过滤的旧入口行为不变"


# ---------------------------------------------------------------------------
# 生图 / 生视频：折进 VideoGenConfig
# ---------------------------------------------------------------------------


async def _media_channel(store: ModelConfigStore, name: str, *, env_var: str, base_url: str, gateway: str = "qihu") -> dict:
    """一个带 env 凭据的生图 / 生视频渠道：``gateway`` 取 ``qihu``（``qihu_unified``）或 ``ark``（``ark_async_task``）。"""
    channel = await store.create_channel(name=name, protocol_family="qihu_unified" if gateway == "qihu" else "ark_async_task", preset=gateway, base_url=base_url)
    await store.add_credential(channel["id"], source="env", env_var=env_var)
    return channel


@pytest.mark.asyncio
async def test_image_and_video_bindings_fold_into_video_gen_fields(store: ModelConfigStore, yaml_key_env: str) -> None:
    config = await _seeded(store, {"models": [_model("m-a", "up-a")], "video_gen": _VIDEO_GEN})
    qihu = await _media_channel(store, "qihu-media", env_var="QIHU_TEST_KEY", base_url="https://api.360.cn")
    await store.create_binding(channel_id=qihu["id"], capability="image", name="360 image", upstream_model="openai/gpt-image-2", params={"provider": "gpt-image-2"})
    await store.create_binding(channel_id=qihu["id"], capability="video", name="360 video", upstream_model="bytedance/seedance-2-0", params={"provider": "seedance"})

    snapshot = await build_registry_snapshot(get_session_factory(), config)

    assert dict(snapshot.video_gen) == {
        "qihu_api_key": yaml_key_env,
        "qihu_base_url": "https://api.360.cn",
        "seedance_video_model": "bytedance/seedance-2-0",
    }, "gpt-image-2 的模型 id 由 provider 写死，只落凭据与端点"
    merged = apply_video_gen(VideoGenConfig(**_VIDEO_GEN), snapshot.video_gen)
    assert (merged.qihu_api_key, merged.qihu_base_url, merged.seedance_video_model) == (yaml_key_env, "https://api.360.cn", "bytedance/seedance-2-0")
    assert (merged.ark_api_key, merged.ai_image_provider) == ("yaml-ark-key", "gpt-image-2"), "没有启用电绑定的槽位沿用 yaml；主选 provider 仍由 yaml 决定"


@pytest.mark.asyncio
async def test_media_bindings_are_ignored_while_video_gen_is_disabled(store: ModelConfigStore) -> None:
    config = await _seeded(store, {"models": [_model("m-a", "up-a")], "video_gen": {**_VIDEO_GEN, "enabled": False}})
    qihu = await _media_channel(store, "qihu-media", env_var="QIHU_TEST_KEY", base_url="https://api.360.cn")
    await store.create_binding(channel_id=qihu["id"], capability="image", name="360 image", upstream_model="openai/gpt-image-2", params={"provider": "gpt-image-2"})

    snapshot = await build_registry_snapshot(get_session_factory(), config)

    assert dict(snapshot.video_gen) == {}, "video_gen 没启用时没有 provider registry 可折，不产出任何覆盖"


@pytest.mark.asyncio
async def test_two_bindings_writing_different_values_to_one_field_keep_the_first_and_skip_the_second(store: ModelConfigStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """``VideoGenConfig`` 一个网关只有一组 key / 端点：两个渠道各写各的值，表达不了，后到的跳过并提醒。"""
    key_a, key_b = "sk-ark-a-" + pysecrets.token_hex(6), "sk-ark-b-" + pysecrets.token_hex(6)
    monkeypatch.setenv("ARK_TEST_KEY_A", key_a)
    monkeypatch.setenv("ARK_TEST_KEY_B", key_b)
    config = await _seeded(store, {"models": [_model("m-a", "up-a")], "video_gen": _VIDEO_GEN})
    ark_a = await _media_channel(store, "ark-a", env_var="ARK_TEST_KEY_A", base_url="https://ark-a.example/api/v3", gateway="ark")
    ark_b = await _media_channel(store, "ark-b", env_var="ARK_TEST_KEY_B", base_url="https://ark-b.example/api/v3", gateway="ark")
    await store.create_binding(channel_id=ark_a["id"], capability="image", name="ark image", upstream_model="doubao-seedream-5-0-pro-260128", params={"provider": "seedream"})
    await store.create_binding(channel_id=ark_b["id"], capability="video", name="ark video", upstream_model="doubao-seedance-2-0-260128", params={"provider": "seedance-ark"})

    snapshot = await build_registry_snapshot(get_session_factory(), config)

    assert dict(snapshot.video_gen) == {"ark_api_key": key_a, "ark_base_url": "https://ark-a.example/api/v3", "seedream_image_model": "doubao-seedream-5-0-pro-260128"}
    assert any("ark video" in warning for warning in snapshot.warnings)
    assert all(key_b not in warning for warning in snapshot.warnings), "提醒里不出现密钥值"


@pytest.mark.asyncio
async def test_a_disabled_channel_hands_its_provider_slot_to_a_healthy_channel(store: ModelConfigStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """停用渠道下的绑定不写 video_gen：同一槽位让给健康渠道的绑定；渠道恢复后两条都生效，先到的写、后到的提醒。"""
    key_a, key_b = "sk-ark-a-" + pysecrets.token_hex(6), "sk-ark-b-" + pysecrets.token_hex(6)
    monkeypatch.setenv("ARK_TEST_KEY_A", key_a)
    monkeypatch.setenv("ARK_TEST_KEY_B", key_b)
    config = await _seeded(store, {"models": [_model("m-a", "up-a")], "video_gen": _VIDEO_GEN})
    old_channel = await _media_channel(store, "ark-old", env_var="ARK_TEST_KEY_A", base_url="https://ark-old.example/api/v3", gateway="ark")
    new_channel = await _media_channel(store, "ark-new", env_var="ARK_TEST_KEY_B", base_url="https://ark-new.example/api/v3", gateway="ark")
    await store.create_binding(channel_id=old_channel["id"], capability="image", name="old image", upstream_model="doubao-seedream-5-0-pro-260128", params={"provider": "seedream"})
    off = await store.update_channel(old_channel["id"], version=old_channel["version"], patch={"enabled": False}, config=config)
    await store.create_binding(channel_id=new_channel["id"], capability="image", name="new image", upstream_model="doubao-seedream-5-0-pro-260128", params={"provider": "seedream"})

    snapshot = await build_registry_snapshot(get_session_factory(), config)

    assert dict(snapshot.video_gen) == {"ark_api_key": key_b, "ark_base_url": "https://ark-new.example/api/v3", "seedream_image_model": "doubao-seedream-5-0-pro-260128"}
    assert any("old image" in warning and "所属渠道已停用" in warning for warning in snapshot.warnings)

    await store.update_channel(old_channel["id"], version=off["version"], patch={"enabled": True}, config=config)
    snapshot = await build_registry_snapshot(get_session_factory(), config)

    assert dict(snapshot.video_gen) == {"ark_api_key": key_a, "ark_base_url": "https://ark-old.example/api/v3", "seedream_image_model": "doubao-seedream-5-0-pro-260128"}
    assert any("new image" in warning for warning in snapshot.warnings), "渠道恢复后同一槽位有两条生效绑定：后到的跳过并提醒，不能静默"


@pytest.mark.asyncio
async def test_hardcoded_model_slot_warns_when_upstream_model_differs(store: ModelConfigStore) -> None:
    config = await _seeded(store, {"models": [_model("m-a", "up-a")], "video_gen": _VIDEO_GEN})
    qihu = await _media_channel(store, "qihu-media", env_var="QIHU_TEST_KEY", base_url="https://api.360.cn")
    await store.create_binding(channel_id=qihu["id"], capability="image", name="360 image", upstream_model="openai/not-the-real-id", params={"provider": "gpt-image-2"})

    snapshot = await build_registry_snapshot(get_session_factory(), config)

    assert "qihu_api_key" in snapshot.video_gen, "凭据与端点照常生效"
    assert any("openai/not-the-real-id" in warning for warning in snapshot.warnings), "绑定的 upstream_model 对写死模型的槽位不生效，要明说"


def test_slot_fields_match_the_provider_registry_key_map() -> None:
    """槽位 → 凭据字段的映射必须与 ``ProviderRegistry`` 各分支条件读的 config 属性一致。"""
    for slot, key_attr in {**ProviderRegistry._IMAGE_PROVIDER_KEY, **ProviderRegistry._VIDEO_PROVIDER_KEY}.items():
        assert SLOT_FIELDS[slot][0] == key_attr, slot
    assert set(SLOT_FIELDS) >= set(IMAGE_PROVIDER_SLOTS) | set(VIDEO_PROVIDER_SLOTS)
