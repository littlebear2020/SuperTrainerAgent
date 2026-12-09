"""model-config：探针限频与记录、首启 seed（含 baseline 快照）。

计划：docs/plans/2026-12-08-model-config-plan.md 批次 1a。对应验证清单
「探针：10 秒冷却生效；日上限按审计表计数；探针**不产生** external_api_calls 行」。
seed 的运行时物化在批次 1b；这里只断言落库形态。

测试里的密钥值都是现场生成的占位串。
"""

from __future__ import annotations

import asyncio
import os
import secrets as pysecrets
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
import sqlalchemy as sa
import yaml

from app.gateway.model_config import probe
from app.gateway.model_config import store as store_mod
from app.gateway.model_config.errors import ModelConfigError
from app.gateway.model_config.store import PROBE_DAILY_LIMIT, ModelConfigStore, ResolvedSecret, load_raw_yaml
from deerflow.config.app_config import AppConfig
from deerflow.persistence.engine import close_engine, get_session_factory, init_engine
from deerflow.persistence.model_channel.model import ModelConfigAuditRow, ModelRegistryBaselineRow, ModelRegistryMetaRow

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture()
async def db(tmp_path):
    await init_engine("sqlite", url=f"sqlite+aiosqlite:///{tmp_path / 'probe_seed.db'}", sqlite_dir=str(tmp_path))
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


async def _channel(store: ModelConfigStore, name: str = "360") -> dict:
    return await store.create_channel(name=name, protocol_family="openai_chat")


async def _llm(store: ModelConfigStore, channel: dict, name: str = "m-a") -> dict:
    return await store.create_binding(channel_id=channel["id"], capability="llm", name=name, upstream_model=f"up-{name}")


async def _count(table: str) -> int:
    async with get_session_factory()() as session:
        return (await session.execute(sa.text(f"SELECT COUNT(*) FROM {table}"))).scalar_one()


async def _dump_db() -> str:
    """整库字符串化——用来断言密钥值没有落到任何一列。"""
    chunks: list[str] = []
    async with get_session_factory()() as session:
        tables = [name for (name,) in (await session.execute(sa.text("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"))).all()]
        for table in tables:
            rows = (await session.execute(sa.text(f'SELECT * FROM "{table}"'))).all()
            chunks.append(f"{table}: {rows!r}")
    return "\n".join(chunks)


async def _probe_audit_row(channel_id: str, *, at: datetime) -> None:
    async with get_session_factory()() as session:
        session.add(ModelConfigAuditRow(id=pysecrets.token_hex(16), created_at=at, actor="x", action="probe", object_type="channel", object_id=channel_id, channel_id=channel_id))
        await session.commit()


# ---------------------------------------------------------------------------
# 探针限频
# ---------------------------------------------------------------------------


async def test_probe_cooldown_is_ten_seconds_per_channel(store: ModelConfigStore) -> None:
    channel = await _channel(store)
    await store.check_probe_allowed(channel["id"], now=100.0)
    with pytest.raises(ModelConfigError) as exc:
        await store.check_probe_allowed(channel["id"], now=109.9)
    assert (exc.value.status, exc.value.code) == (429, "probe_cooldown")
    await store.check_probe_allowed(channel["id"], now=110.0)  # 满 10 秒放行

    other = await _channel(store, "other")
    await store.check_probe_allowed(other["id"], now=110.0)  # 另一渠道互不影响


async def test_probe_cooldown_is_per_process_not_per_store(db) -> None:
    """冷却放**进程内** dict：router 每个请求新建一个 store，冷却必须跨实例共享，否则永远拦不住。"""
    channel = await _channel(ModelConfigStore(db))
    await ModelConfigStore(db).check_probe_allowed(channel["id"], now=100.0)
    with pytest.raises(ModelConfigError) as exc:
        await ModelConfigStore(db).check_probe_allowed(channel["id"], now=100.5)  # 另一个实例仍被拦
    assert (exc.value.status, exc.value.code) == (429, "probe_cooldown")

    store_mod.reset_probe_cooldowns()  # 进程重启的等价物
    await ModelConfigStore(db).check_probe_allowed(channel["id"], now=100.6)


async def test_probe_daily_limit_counts_todays_audit_rows(store: ModelConfigStore) -> None:
    channel = await _channel(store)
    # 以 UTC 日界为准取「今天」与「昨天」（审计行的 created_at 按 UTC 墙钟落库），不依赖跑测试的时刻
    day_start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    for _ in range(5):
        await _probe_audit_row(channel["id"], at=day_start - timedelta(hours=1))  # 昨天的不计入今日上限
    for _ in range(PROBE_DAILY_LIMIT - 1):
        await _probe_audit_row(channel["id"], at=day_start + timedelta(minutes=5))
    await store.check_probe_allowed(channel["id"], now=500.0)  # 今日已有 上限-1 条：放行

    await _probe_audit_row(channel["id"], at=day_start + timedelta(minutes=6))
    with pytest.raises(ModelConfigError) as exc:
        await store.check_probe_allowed(channel["id"], now=1000.0)
    assert (exc.value.status, exc.value.code) == (429, "probe_daily_limit")
    other = await _channel(store, "other")
    await store.check_probe_allowed(other["id"], now=1000.0)  # 上限按渠道各算各的


async def test_concurrent_probe_checks_admit_exactly_one(store: ModelConfigStore) -> None:
    """限流是「先查后写」：冷却时间戳要到查完日计数（一次 await）之后才落，两个并发请求都会读到
    「没探过」而双双放行。校验与占位必须原子——同一渠道并发 4 个请求，只放行 1 个。"""
    store_mod.reset_probe_cooldowns()
    channel = await _channel(store)
    results = await asyncio.gather(*(store.check_probe_allowed(channel["id"]) for _ in range(4)), return_exceptions=True)
    passed = [result for result in results if not isinstance(result, BaseException)]
    rejected = [result for result in results if isinstance(result, BaseException)]
    assert len(passed) == 1, f"只应放行一个，实际放行 {len(passed)} 个"
    assert {error.code for error in rejected} == {"probe_cooldown"}


async def test_a_rejected_probe_check_leaves_no_cooldown_behind(store: ModelConfigStore) -> None:
    """日上限拒掉的请求不留冷却占位：否则上限回落后（跨日、或只是库抖动）管理员还要白等 10 秒。"""
    store_mod.reset_probe_cooldowns()
    channel = await _channel(store)
    day_start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    for _ in range(PROBE_DAILY_LIMIT):
        await _probe_audit_row(channel["id"], at=day_start + timedelta(minutes=5))
    with pytest.raises(ModelConfigError) as exc:
        await store.check_probe_allowed(channel["id"], now=100.0)
    assert exc.value.code == "probe_daily_limit"
    assert channel["id"] not in store_mod._PROBE_LAST


@pytest.fixture()
def utc_plus_eight(monkeypatch: pytest.MonkeyPatch):
    """把进程本地时区固定成 UTC+8：日界口径对不对，要在一个与 UTC 不同的时区下才看得出来。"""
    previous = os.environ.get("TZ")
    monkeypatch.setenv("TZ", "Asia/Shanghai")
    time.tzset()
    try:
        yield
    finally:
        if previous is None:
            monkeypatch.delenv("TZ", raising=False)
        else:
            monkeypatch.setenv("TZ", previous)
        time.tzset()


async def test_probe_daily_limit_follows_the_utc_day_boundary(store: ModelConfigStore, utc_plus_eight: None) -> None:
    """审计行的 created_at 按 UTC 墙钟落库；日界若取本地零点，SQLite 下比较用的墙钟会错出一个时区。"""
    channel = await _channel(store)
    for _ in range(PROBE_DAILY_LIMIT):
        await _probe_audit_row(channel["id"], at=datetime(2026, 12, 9, 17, 0, tzinfo=UTC))
    # 此刻是 UTC 18:30，已是上海时间的次日 02:30：按 UTC 日界，今天的 50 条全在窗口里
    with pytest.raises(ModelConfigError) as exc:
        await store.check_probe_allowed(channel["id"], now=1.0, clock=datetime(2026, 12, 9, 18, 30, tzinfo=UTC))
    assert (exc.value.status, exc.value.code) == (429, "probe_daily_limit")

    yesterday = await _channel(store, "yesterday")
    for _ in range(PROBE_DAILY_LIMIT):
        await _probe_audit_row(yesterday["id"], at=datetime(2026, 12, 8, 17, 0, tzinfo=UTC))
    await store.check_probe_allowed(yesterday["id"], now=2.0, clock=datetime(2026, 12, 9, 18, 30, tzinfo=UTC)), "UTC 的前一天不计入"


async def test_probe_validation_rejects_a_channel_without_an_endpoint(store: ModelConfigStore) -> None:
    """渠道与绑定都没填端点是要管理员改的输入错误：在冷却校验之前就拒绝，不占冷却额度、不落探活结论。"""
    channel = await store.create_channel(name="bare", protocol_family="openai_chat")
    with pytest.raises(ModelConfigError) as exc:
        probe.validate(channel, {"params": {}}, ResolvedSecret("fake-abc", "env", "k1"), probe.TIER_CONNECT)
    assert exc.value.code == "missing_base_url"


async def test_other_audit_actions_do_not_count_toward_probe_limit(store: ModelConfigStore) -> None:
    channel = await _channel(store, "360")
    for _ in range(PROBE_DAILY_LIMIT):
        await store.update_channel(channel["id"], version=(await store.get_channel(channel["id"]))["version"], patch={"sort_order": 1})
    await store.check_probe_allowed(channel["id"], now=1.0)  # 渠道更新不是探针


# ---------------------------------------------------------------------------
# 探针记录
# ---------------------------------------------------------------------------


async def test_record_probe_updates_binding_and_writes_audit_only(store: ModelConfigStore) -> None:
    channel = await _channel(store)
    binding = await _llm(store, channel)
    assert await _count("external_api_calls") == 0
    version_before = await store.registry_version()

    ok_row = await store.record_probe(channel_id=channel["id"], binding_id=binding["id"], ok=True, endpoint="https://api.360.cn/v1/models", http_status=200, duration_ms=120, estimated_cost=0.0)
    assert ok_row["action"] == "probe" and ok_row["http_status"] == 200 and ok_row["duration_ms"] == 120
    assert ok_row["changes"] == {"probe_status": [None, "pass"]}
    after = await store.get_binding(binding["id"])
    assert after["probe_status"] == "pass" and after["probe_at"] and after["last_probe_error"] is None
    assert after["version"] == binding["version"], "探活结论是系统写入，不抬绑定的乐观锁版本戳——否则「保存后探活 → 启用」必然 409"

    secret = "sk-live-" + pysecrets.token_hex(6)
    await store.record_probe(channel_id=channel["id"], binding_id=binding["id"], ok=False, error=f"401 invalid api key: {secret}", http_status=401, duration_ms=80, secrets=[secret])
    failed = await store.get_binding(binding["id"])
    assert failed["probe_status"] == "fail" and secret not in (failed["last_probe_error"] or "")
    assert "***" in failed["last_probe_error"]

    probe_rows = [row for row in await store.list_audit(limit=200) if row["action"] == "probe"]
    assert len(probe_rows) == 2 and {row["http_status"] for row in probe_rows} == {200, 401}
    assert secret not in str(probe_rows)
    assert await _count("external_api_calls") == 0, "探针不写成本账本"
    assert await store.registry_version() == version_before, "探活只写探活三列 + 审计行：不抬名册版本戳（否则每次探活都触发一次名册重建）"


async def test_record_probe_for_channel_only(store: ModelConfigStore) -> None:
    channel = await _channel(store)
    row = await store.record_probe(channel_id=channel["id"], ok=False, error="connect timeout", endpoint="https://api.360.cn/v1/models", http_status=None, duration_ms=3000)
    assert row["object_type"] == "channel" and row["channel_id"] == channel["id"] and row["changes"] == {"probe_status": [None, "fail"]}


# ---------------------------------------------------------------------------
# seed
# ---------------------------------------------------------------------------


def _model(name: str, model: str, *, use: str = "deerflow.models.patched_openai:PatchedChatOpenAI", key: str = "$QIHU_TEST_KEY", endpoint_key: str = "base_url", endpoint: str | None = "https://api.360.cn/v1", **extra) -> dict:
    entry = {"name": name, "use": use, "model": model, "api_key": key, **extra}
    if endpoint_key:
        entry[endpoint_key] = endpoint
    return entry


def _config(raw: dict) -> AppConfig:
    """照 ``AppConfig.from_file`` 的口径把原始 yaml 解析成 AppConfig（``$VAR`` 在此被解析成真值）。"""
    return AppConfig.model_validate(AppConfig.resolve_env_variables({"sandbox": {"use": "local"}, "models": raw.get("models", []), "tools": raw.get("tools", [])}))


async def test_seed_migrates_yaml_roster_once_and_never_stores_the_key(store: ModelConfigStore, yaml_key_env: str) -> None:
    real_key = yaml_key_env
    raw = {
        "models": [
            _model("m-a", "up-a", modes=["flash"], max_tokens=100),
            _model("m-b", "up-b"),
            _model("m-c", "up-c", use="deerflow.models.patched_deepseek:PatchedChatDeepSeek", endpoint_key="api_base", endpoint=None),
        ]
    }
    config = _config(raw)

    report = await store.seed_if_needed(config=config, raw_yaml=raw)

    assert report.seeded is True and (report.models, report.channels, report.bindings) == (3, 2, 3)
    assert report.warnings == []
    channels = {channel["name"]: channel for channel in await store.list_channels()}
    # 按（凭据引用, 端点）分组：两条同网关的共用「360」，无端点的 deepseek 单独一条
    assert set(channels) == {"360", "360-2"}
    assert channels["360"]["preset"] == "qihu" and channels["360"]["base_url"] == "https://api.360.cn/v1"
    assert channels["360-2"]["base_url"] is None
    for channel in channels.values():
        (cred,) = channel["credentials"]
        assert (cred["source"], cred["env_var"], cred["active"]) == ("env", "QIHU_TEST_KEY", True), "凭据只建 env 引用"

    bindings = await store.list_bindings("llm")
    assert [binding["name"] for binding in bindings] == ["m-a", "m-b", "m-c"], "绑定顺序 = yaml 顺序"
    assert [binding["priority"] for binding in bindings] == [1, 2, 3]
    assert [binding["is_system_default"] for binding in bindings] == [True, False, False], "yaml 第一条写成系统默认"
    assert [binding["channel_name"] for binding in bindings] == ["360", "360", "360-2"]
    assert [binding["visible_to_users"] for binding in bindings] == [True, False, False], "LLM 可见性沿用 modes"
    assert bindings[0]["params"]["max_tokens"] == 100 and bindings[0]["params"]["modes"] == ["flash"]
    for binding in bindings:
        assert "api_key" not in binding["params"] and "base_url" not in binding["params"] and "api_base" not in binding["params"]

    # baseline：每条 yaml 模型一行原始条目，api_key 保持 $VAR 引用形态
    async with get_session_factory()() as session:
        baseline = {row.name: row.entry_json for row in (await session.execute(sa.select(ModelRegistryBaselineRow))).scalars().all()}
    assert set(baseline) == {"m-a", "m-b", "m-c"}
    assert baseline["m-a"]["api_key"] == "$QIHU_TEST_KEY" and baseline["m-c"]["use"].endswith("PatchedChatDeepSeek")

    assert real_key not in await _dump_db(), "解析后的密钥值不得落到任何一列"
    summary = await store.registry_summary()
    assert summary["seeded"] is True and summary["seed"]["models"] == 3
    assert summary["counts"] == {"channels": 2, "credentials": 2, "bindings": 3}
    assert summary["registry_version"] == 1

    again = await store.seed_if_needed(config=config, raw_yaml=raw)
    assert again.seeded is False
    assert (await store.registry_summary())["counts"] == summary["counts"]
    assert await store.registry_version() == 1, "重复 seed 不写库、不抬版本戳"


async def test_seed_does_not_copy_a_literal_secret(store: ModelConfigStore) -> None:
    """yaml 里直接写明文 key：不建凭据（迁移不复制任何明文），记 warning，baseline 也只留占位符。"""
    literal = "sk-literal-" + pysecrets.token_hex(8)
    raw = {"models": [_model("m-a", "up-a", key=literal)]}
    report = await store.seed_if_needed(config=_config(raw), raw_yaml=raw)
    assert report.seeded and report.channels == 1
    assert any("不是 env 引用" in warning for warning in report.warnings)
    (channel,) = await store.list_channels()
    assert channel["credentials"] == []
    async with get_session_factory()() as session:
        (row,) = (await session.execute(sa.select(ModelRegistryBaselineRow))).scalars().all()
    assert row.entry_json["api_key"] == "<redacted>"
    assert literal not in await _dump_db()


async def test_seed_registers_keyless_tool_channels_on_top(store: ModelConfigStore, monkeypatch: pytest.MonkeyPatch, yaml_key_env: str) -> None:
    monkeypatch.setenv("JINA_TEST_KEY", "jina-" + pysecrets.token_hex(6))
    raw = {
        "models": [_model("m-a", "up-a")],
        "tools": [
            {"name": "web_search", "group": "web", "use": "deerflow.community.ddg_search.tools:web_search_tool", "max_results": 5},
            {"name": "web_fetch", "group": "web", "use": "deerflow.community.jina_ai.tools:web_fetch_tool", "api_key": "$JINA_TEST_KEY"},
            {"name": "bash", "group": "bash", "use": "deerflow.sandbox.tools:bash_tool"},  # 不在登记范围内的工具不建渠道
        ],
    }
    report = await store.seed_if_needed(config=_config(raw), raw_yaml=raw)
    channels = {channel["name"]: channel for channel in await store.list_channels()}
    assert set(channels) == {"360", "DuckDuckGo", "Jina Reader"}
    assert (channels["DuckDuckGo"]["protocol_family"], channels["DuckDuckGo"]["credentials"]) == ("ddg_search", [])
    jina = channels["Jina Reader"]
    assert (jina["protocol_family"], jina["base_url"]) == ("reader_fetch", "https://r.jina.ai")
    assert [(c["source"], c["env_var"]) for c in jina["credentials"]] == [("env", "JINA_TEST_KEY")]

    search = await store.list_bindings("search")
    fetch = await store.list_bindings("fetch")
    assert [(b["name"], b["priority"], b["params"]) for b in search] == [("DuckDuckGo 搜索", 1, {"max_results": 5})]
    assert [(b["name"], b["priority"]) for b in fetch] == [("Jina 抓取", 1)]
    assert "api_key" not in fetch[0]["params"]
    assert [b["priority"] for b in await store.list_bindings("llm")] == [1], "LLM 的优先级不受其他能力影响"
    assert report.bindings == 3


async def test_seeded_tool_channel_and_binding_stay_editable(store: ModelConfigStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """seed 不走写入口校验、直接落库；落库的值必须也过得了之后任何一次 PATCH 的校验——
    否则「Jina Reader」这种带空格的渠道名 / 标签一旦导入就再也改不了，连切启停都会 422。"""
    monkeypatch.setenv("JINA_TEST_KEY", "jina-" + pysecrets.token_hex(6))
    raw = {"models": [_model("m-a", "up-a")], "tools": [{"name": "web_fetch", "group": "web", "use": "deerflow.community.jina_ai.tools:web_fetch_tool", "api_key": "$JINA_TEST_KEY"}]}
    await store.seed_if_needed(config=_config(raw), raw_yaml=raw)
    jina = next(channel for channel in await store.list_channels() if channel["preset"] == "jina")
    (binding,) = await store.list_bindings("fetch")
    assert (jina["name"], binding["upstream_model"]) == ("Jina Reader", "Jina Reader")

    toggled = await store.update_channel(jina["id"], version=jina["version"], patch={"enabled": False})
    assert toggled["enabled"] is False
    off = await store.update_binding(binding["id"], version=binding["version"], patch={"enabled": False})
    assert off["enabled"] is False


async def test_seed_without_tool_section_adds_nothing_extra(store: ModelConfigStore) -> None:
    raw = {"models": [_model("m-a", "up-a")]}
    report = await store.seed_if_needed(config=_config(raw), raw_yaml=raw)
    assert (report.channels, report.bindings) == (1, 1)
    assert {channel["name"] for channel in await store.list_channels()} == {"360"}


async def test_seed_skips_models_missing_from_loaded_config_and_warns(store: ModelConfigStore) -> None:
    raw = {"models": [_model("m-a", "up-a")]}
    raw_with_ghost = {**raw, "models": [raw["models"][0], _model("ghost", "up-ghost")]}
    report = await store.seed_if_needed(config=_config(raw), raw_yaml=raw_with_ghost)
    assert any("ghost" in warning for warning in report.warnings)
    assert [b["name"] for b in await store.list_bindings("llm")] == ["m-a"]


async def test_seed_writes_audit_and_marker(store: ModelConfigStore, yaml_key_env: str) -> None:
    raw = {"models": [_model("m-a", "up-a")]}
    await store.seed_if_needed(config=_config(raw), raw_yaml=raw)
    (seed_audit,) = [row for row in await store.list_audit() if row["action"] == "seed"]
    assert seed_audit["actor"] == "seed" and seed_audit["changes"] == {"baseline": [0, 1], "bindings": [0, 1], "channels": [0, 1]}
    async with get_session_factory()() as session:
        marker = await session.get(ModelRegistryMetaRow, "seed")
        version = await session.get(ModelRegistryMetaRow, "registry_version")
    assert marker is not None and marker.int_value == 1 and marker.json_value["models"] == 1
    assert version is not None and version.int_value == 1


async def test_seed_loses_cleanly_when_another_instance_seeds_first(store: ModelConfigStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """多实例同时首启：检查过「还没 seed」之后、写事务开始之前，另一个实例抢先落库——本实例必须整体放弃，
    不写重任何一行，也不抬版本戳。在写事务入口前插入一次完整的「被抢先」来模拟。"""
    raw = {"models": [_model("m-a", "up-a")]}
    config = _config(raw)
    real_write = ModelConfigStore._write

    @asynccontextmanager
    async def raced_write(self: ModelConfigStore):
        if self.actor == store.actor:
            await ModelConfigStore(get_session_factory(), actor="other-instance").seed_if_needed(config=config, raw_yaml=raw)
        async with real_write(self) as session:
            yield session

    monkeypatch.setattr(ModelConfigStore, "_write", raced_write)
    report = await store.seed_if_needed(config=config, raw_yaml=raw)
    assert report.seeded is False
    assert (await store.registry_summary())["counts"] == {"channels": 1, "credentials": 1, "bindings": 1}
    assert await store.registry_version() == 1, "落败的 seed 不写库、不抬版本戳"


async def test_seed_groups_keyless_models_by_endpoint(store: ModelConfigStore) -> None:
    raw = {"models": [_model("local-a", "a", key="", endpoint="http://localhost:8000/v1"), _model("local-b", "b", key="", endpoint="http://localhost:8000/v1")]}
    report = await store.seed_if_needed(config=_config(raw), raw_yaml=raw)
    assert report.channels == 1
    (channel,) = await store.list_channels()
    assert channel["name"] == "localhost:8000" and channel["preset"] == "openai_compatible" and channel["credentials"] == []


async def test_seed_keeps_names_that_share_one_upstream_model(store: ModelConfigStore, yaml_key_env: str) -> None:
    """同一把 key + 同一网关下多个注册名共用一个 model（如「思考开 / 关」两条，或同一模型的三个预设）：
    表上 (channel_id, capability, upstream_model) 有唯一索引，同 model 的第二、第三条要各落到另一个渠道——
    否则整批回滚、标记不落，每次启动都 seed 失败，库里永远空着。"""
    raw = {
        "models": [
            _model("m-on", "up-shared"),
            _model("m-off", "up-shared", thinking={"type": "disabled"}),
            _model("m-fast", "up-shared", max_tokens=64),
        ]
    }

    report = await store.seed_if_needed(config=_config(raw), raw_yaml=raw)

    assert report.seeded and (report.models, report.channels, report.bindings) == (3, 3, 3) and report.warnings == []
    bindings = await store.list_bindings("llm")
    assert [binding["name"] for binding in bindings] == ["m-on", "m-off", "m-fast"], "三条都进库，顺序不变"
    assert len({binding["channel_id"] for binding in bindings}) == 3
    assert [binding["is_system_default"] for binding in bindings] == [True, False, False], "yaml 第一条仍是系统默认"
    channels = {channel["id"]: channel for channel in await store.list_channels()}
    used = [channels[binding["channel_id"]] for binding in bindings]
    assert len({(channel["base_url"], channel["credentials"][0]["env_var"]) for channel in used}) == 1, "三条沿用同一把凭据与同一个端点"
    assert [channel["name"] for channel in used] == ["360", "360-2", "360-3"]


async def test_seed_keeps_only_the_first_of_duplicate_names(store: ModelConfigStore, yaml_key_env: str) -> None:
    """同一个注册名出现多次：只导入第一条（运行时按名字取模型本来也只取到第一条），并留 warning。"""
    raw = {"models": [_model("m-dup", "up-first"), _model("m-dup", "up-second")]}

    report = await store.seed_if_needed(config=_config(raw), raw_yaml=raw)

    assert [(binding["name"], binding["upstream_model"]) for binding in await store.list_bindings("llm")] == [("m-dup", "up-first")]
    assert any("m-dup" in warning for warning in report.warnings)


async def test_infer_preset() -> None:
    assert store_mod._infer_preset("QIHU_API_KEY", "https://api.360.cn/v1") == ("qihu", "360")
    assert store_mod._infer_preset("ARK_API_KEY", "https://ark.cn-beijing.volces.com/api/v3") == ("ark", "火山方舟")
    assert store_mod._infer_preset("SPARK_API_KEY", "https://gw.example.com/v1") == ("openai_compatible", "gw.example.com")
    assert store_mod._infer_preset(None, None) == ("openai_compatible", "自定义网关")


async def test_load_raw_yaml_keeps_env_references(tmp_path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"models": [_model("m-a", "up-a")]}), encoding="utf-8")
    raw = load_raw_yaml(str(path))
    assert raw["models"][0]["api_key"] == "$QIHU_TEST_KEY"
