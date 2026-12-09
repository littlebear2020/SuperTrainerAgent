"""model-config 批次 1b：名册时钟（``registry_clock.py``）。

对应计划验证清单的行为级条目：
- 「lifespan 完成后**首个请求**即命中库名册，``registry_source`` 无 degraded 标记（首发已 await，不依赖轮询时序）」
- 「写库后不发请求、不重启，≤3s 内可见新模型（周期轮询生效）」
- 「首发失败路径：故意让首版构建抛错 → 进程照常起、``registry_source="yaml-degraded"``、日志有 error；
  DB 恢复后下个周期自动清除标记」
- 「``MODEL_REGISTRY_SOURCE=yaml`` 时名册 = yaml」「``registry_source`` 三态」

测试里的密钥值都是现场生成的占位串。
"""

from __future__ import annotations

import asyncio
import logging
import secrets as pysecrets
import time

import pytest
import pytest_asyncio
import yaml
from fastapi import FastAPI

from app.gateway.model_config import bootstrap
from app.gateway.model_config import registry_clock as clock
from app.gateway.model_config.materialize import RegistryBuildError
from app.gateway.model_config.store import ModelConfigStore
from deerflow.config.app_config import AppConfig, get_app_config, reset_app_config, set_app_config
from deerflow.persistence.engine import close_engine, get_session_factory, init_engine

_VIDEO_GEN = {"enabled": True, "ai_image_provider": "gpt-image-2", "qihu_api_key": "yaml-qihu-key", "qihu_base_url": "https://yaml-360.example"}


@pytest_asyncio.fixture()
async def db(tmp_path):
    await init_engine("sqlite", url=f"sqlite+aiosqlite:///{tmp_path / 'registry_clock.db'}", sqlite_dir=str(tmp_path))
    try:
        yield get_session_factory()
    finally:
        await close_engine()


@pytest.fixture(autouse=True)
def yaml_key_env(monkeypatch: pytest.MonkeyPatch) -> str:
    value = "sk-yaml-" + pysecrets.token_hex(8)
    monkeypatch.setenv("QIHU_TEST_KEY", value)
    return value


@pytest.fixture()
def fast_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    """把轮询周期缩到 50ms：用例里等得到「下一个周期」，又不必真等 3 秒。"""
    monkeypatch.setattr(clock, "POLL_SECONDS", 0.05)


@pytest_asyncio.fixture()
async def clock_app():
    """一个只带 ``state`` 的 app；用例退出时顺手停掉时钟，不留后台任务。"""
    reset_app_config()
    clock.reset_registry_state()
    app = FastAPI()
    try:
        yield app
    finally:
        await clock.stop_registry_clock(app)
        clock.reset_registry_state()
        reset_app_config()


def _model(name: str, model: str, **extra) -> dict:
    return {"name": name, "use": "deerflow.models.patched_openai:PatchedChatOpenAI", "model": model, "api_key": "$QIHU_TEST_KEY", "base_url": "https://api.360.cn/v1", **extra}


def _config(raw: dict) -> AppConfig:
    return AppConfig.model_validate(AppConfig.resolve_env_variables({"sandbox": {"use": "local"}, **raw}))


async def _seeded(store: ModelConfigStore, raw: dict) -> AppConfig:
    config = _config(raw)
    await store.seed_if_needed(config=config, raw_yaml=raw)
    return config


def _live_names() -> list[str]:
    return [model.name for model in get_app_config().models]


async def _wait_until(predicate, timeout: float = 3.0) -> bool:
    """有界等待：超时返回 False（用例随即失败），不静默放行。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.02)
    return bool(predicate())


async def _add_llm(store: ModelConfigStore, name: str) -> None:
    channel = (await store.list_channels())[0]
    await store.create_binding(channel_id=channel["id"], capability="llm", name=name, upstream_model=f"up-{name}")


def test_registry_status_is_yaml_before_any_clock_runs() -> None:
    """没起时钟（单测、没接 SQL 后端的部署）不是故障：来源是 yaml，不带 degraded 标记。"""
    clock.reset_registry_state()

    assert clock.registry_source() == "yaml"
    assert bootstrap.registry_source() == "yaml", "对外口径只有一处"
    assert clock.registry_status() == {"registry_source": "yaml", "registry_error": None, "registry_error_code": None, "media_restart_pending": False, "materialize_warnings": []}
    assert clock.POLL_SECONDS <= 3.0


@pytest.mark.asyncio
async def test_first_snapshot_is_awaited_before_start_returns(db, clock_app) -> None:
    store = ModelConfigStore(db)
    config = await _seeded(store, {"models": [_model("m-a", "up-a"), _model("m-b", "up-b")]})
    await _add_llm(store, "m-db")
    set_app_config(config)

    await clock.start_registry_clock(clock_app, config)

    # 没有任何等待：start 返回时首版快照已经就位
    assert _live_names() == ["m-a", "m-b", "m-db"]
    assert clock.registry_source() == "db"
    assert [model.name for model in config.models] == ["m-a", "m-b"], "yaml 基线对象不被改写"
    assert clock.registry_status()["registry_error"] is None


@pytest.mark.asyncio
async def test_a_write_is_only_picked_up_by_the_poller(db, clock_app, monkeypatch: pytest.MonkeyPatch) -> None:
    """把轮询周期拉到很长：写库之后快照纹丝不动，直到下一次刷新——可见性靠的就是周期轮询。"""
    monkeypatch.setattr(clock, "POLL_SECONDS", 3600.0)
    store = ModelConfigStore(db)
    config = await _seeded(store, {"models": [_model("m-a", "up-a")]})
    set_app_config(config)
    await clock.start_registry_clock(clock_app, config)

    await _add_llm(store, "m-db")
    assert _live_names() == ["m-a"], "轮询没跑到：读侧仍是旧快照（读侧自身永不触库）"

    assert await clock.refresh_if_stale(config) is True
    assert _live_names() == ["m-a", "m-db"]

    assert await clock.refresh_if_stale(config) is False, "版本戳没变就不重建"


@pytest.mark.asyncio
async def test_a_probe_does_not_rebuild_the_roster(db, clock_app, monkeypatch: pytest.MonkeyPatch) -> None:
    """探活只写绑定的探活三列 + 审计行，运行时名册里没有它们：一次探活不该让时钟整份重建。"""
    monkeypatch.setattr(clock, "POLL_SECONDS", 3600.0)
    store = ModelConfigStore(db)
    config = await _seeded(store, {"models": [_model("m-a", "up-a")]})
    set_app_config(config)
    await clock.start_registry_clock(clock_app, config)

    binding = (await store.list_bindings("llm"))[0]
    await store.record_probe(channel_id=binding["channel_id"], binding_id=binding["id"], ok=True, endpoint="https://api.360.cn/v1/models", http_status=200, duration_ms=5)

    assert await clock.refresh_if_stale(config) is False, "探活不抬版本戳：名册不用重建"
    assert (await store.get_binding(binding["id"]))["probe_status"] == "pass", "结论照样落库，管理页读得到"


@pytest.mark.asyncio
async def test_a_write_becomes_visible_within_three_seconds_without_a_request_or_restart(db, clock_app, fast_poll: None) -> None:
    store = ModelConfigStore(db)
    config = await _seeded(store, {"models": [_model("m-a", "up-a")]})
    set_app_config(config)
    await clock.start_registry_clock(clock_app, config)

    await _add_llm(store, "m-db")

    assert await _wait_until(lambda: "m-db" in _live_names()), "≤3s 内可见"


@pytest.mark.asyncio
async def test_first_build_failure_degrades_explicitly_and_self_heals(db, clock_app, fast_poll: None, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """库暂时不可用：进程照常起、服务 yaml 基线并显式进入 degraded；恢复后下个周期自动清除。"""
    store = ModelConfigStore(db)
    config = await _seeded(store, {"models": [_model("m-a", "up-a"), _model("m-b", "up-b")]})
    set_app_config(config)
    real_build = clock.build_registry_snapshot
    attempts = {"count": 0}

    async def flaky(*args, **kwargs):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise OSError("db down")
        return await real_build(*args, **kwargs)

    monkeypatch.setattr(clock, "build_registry_snapshot", flaky)
    with caplog.at_level(logging.ERROR, logger="app.gateway.model_config.registry_clock"):
        await clock.start_registry_clock(clock_app, config)

        assert clock.registry_source() == "yaml-degraded"
        assert "db down" in clock.registry_status()["registry_error"]
        assert _live_names() == ["m-a", "m-b"], "降级期间服务 yaml 基线"
        assert await _wait_until(lambda: clock.registry_source() == "db"), "故障恢复后下个周期自愈"
        assert clock.registry_status()["registry_error"] is None
        assert _live_names() == ["m-a", "m-b"]
    assert any(record.levelno == logging.ERROR for record in caplog.records), "首发失败要留 error 日志"


@pytest.mark.asyncio
async def test_the_admin_facing_failure_reason_is_one_capped_line(db, clock_app, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """管理页只拿到异常的首行（截到 200 字）：驱动异常的正文常带 SQL 片段与库地址，原文只留在日志里。"""
    store = ModelConfigStore(db)
    config = await _seeded(store, {"models": [_model("m-a", "up-a")]})
    set_app_config(config)
    sql = "[SQL: SELECT model_registry_meta.key FROM model_registry_meta]"

    async def broken(*args, **kwargs):
        raise RuntimeError("unable to open database file\n" + sql + "\n(Background on this error at: https://sqlalche.me/e/20/e3q8)")

    monkeypatch.setattr(clock, "build_registry_snapshot", broken)
    with caplog.at_level(logging.ERROR, logger="app.gateway.model_config.registry_clock"):
        await clock.start_registry_clock(clock_app, config)

    reason = clock.registry_status()["registry_error"]
    assert reason == "RuntimeError: unable to open database file"
    assert "[SQL:" not in reason
    assert any(sql in record.getMessage() for record in caplog.records), "排查用的原文留在日志里"

    # 单行但超长（例如把整条报文回显进消息的驱动）：同样截断
    clock._record_failure("build_failed", "RuntimeError: " + "y" * 500)
    capped = clock.registry_status()["registry_error"]
    assert len(capped) <= 200 and capped.endswith("…"), "单行超长也要截断"


@pytest.mark.asyncio
async def test_later_build_failure_keeps_the_previous_snapshot_and_surfaces_the_error(db, clock_app, fast_poll: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """已经有一份成功的快照时重建失败：继续服务它（不回退 yaml），把原因摆到管理页；同一个版本戳不反复重试。"""
    store = ModelConfigStore(db)
    config = await _seeded(store, {"models": [_model("m-a", "up-a")]})
    set_app_config(config)
    await clock.start_registry_clock(clock_app, config)
    await _add_llm(store, "m-db")
    assert await _wait_until(lambda: "m-db" in _live_names())

    calls = {"count": 0}

    async def broken(*args, **kwargs):
        calls["count"] += 1
        raise RegistryBuildError("mode_default_missing", "mode_defaults.flash 指不到名册里的模型")

    monkeypatch.setattr(clock, "build_registry_snapshot", broken)
    channel = (await store.list_channels())[0]
    await store.update_channel(channel["id"], version=channel["version"], patch={"sort_order": 7})  # 任意一次写：版本戳 +1

    assert await _wait_until(lambda: clock.registry_status()["registry_error_code"] == "mode_default_missing")
    assert clock.registry_source() == "db"
    assert "m-db" in _live_names(), "上一份快照继续服务"

    attempts = calls["count"]
    assert await clock.refresh_if_stale(config) is False
    assert calls["count"] == attempts, "数据性的构建失败在同一版本戳下不反复重试；下一次写（版本戳变化）才再试"


@pytest.mark.asyncio
async def test_fixing_the_yaml_baseline_retries_a_data_related_build_failure(db, clock_app, monkeypatch: pytest.MonkeyPatch) -> None:
    """数据性的构建失败不改库版本戳：管理员改 config.yaml 修正之后，下个周期要重试——而不是等到库里下一次写入。"""
    monkeypatch.setenv("QIHU_TEST_KEY_B", "sk-yaml-b-" + pysecrets.token_hex(8))
    store = ModelConfigStore(db)
    # flash 档的默认是 m-a；m-a 的凭据是另一个 env 引用（单独一个渠道，待会儿删掉它的凭据）
    config = await _seeded(store, {"models": [_model("m-b", "up-b", modes=["flash"]), {**_model("m-a", "up-a", modes=["flash"]), "api_key": "$QIHU_TEST_KEY_B"}], "mode_defaults": {"flash": "m-a"}})
    set_app_config(config)
    await clock.start_registry_clock(clock_app, config)
    assert _live_names() == ["m-b", "m-a"]

    m_a = next(binding for binding in await store.list_bindings("llm") if binding["name"] == "m-a")
    (credential,) = (await store.get_channel(m_a["channel_id"]))["credentials"]
    monkeypatch.delenv("QIHU_TEST_KEY_B")  # m-a 的 env 凭据解析不出来了（渠道有凭据行、值取不到：不回落 yaml）
    await store.update_credential(m_a["channel_id"], credential["id"], version=credential["version"], label="改个备注")  # 库里的一次写入：版本戳变了

    assert await clock.refresh_if_stale(config) is False, "m-a 的凭据取不到、flash 的默认指着它：重建失败，继续用上一份名册"
    assert clock.registry_status()["registry_error_code"] == "mode_default_missing"
    assert await clock.refresh_if_stale(config) is False, "版本戳没变、yaml 没动：不反复试"

    set_app_config(config.model_copy(update={"mode_defaults": {"flash": "m-b"}}))  # 管理员把 config.yaml 里的引用改到还能用的模型（yaml 热重载后基线换人）

    assert await clock.refresh_if_stale(config) is True, "基线变了就该重试"
    assert clock.registry_status()["registry_error"] is None
    assert _live_names() == ["m-b"], "m-a 的凭据取不到，不在名册里；flash 的默认跟着基线指向 m-b"


@pytest.mark.asyncio
async def test_a_transient_blip_does_not_mask_a_definitive_build_error(db, clock_app, monkeypatch: pytest.MonkeyPatch) -> None:
    """数据性的构建失败之后又抖了一下库：抖动过去要重新给出真正的原因，不能把管理页停在「库不可用」上。"""

    async def broken(*args, **kwargs):
        raise RegistryBuildError("mode_default_missing", "mode_defaults.flash 指不到名册里的模型")

    store = ModelConfigStore(db)
    config = await _seeded(store, {"models": [_model("m-a", "up-a")]})
    set_app_config(config)
    await clock.start_registry_clock(clock_app, config)
    monkeypatch.setattr(clock, "build_registry_snapshot", broken)
    channel = (await store.list_channels())[0]
    await store.update_channel(channel["id"], version=channel["version"], patch={"sort_order": 7})  # 任意一次写：版本戳 +1

    assert await clock.refresh_if_stale(config) is False
    assert clock.registry_status()["registry_error_code"] == "mode_default_missing"

    real_read = clock._read_version

    async def blip(*args, **kwargs):
        raise OSError("connection reset")

    monkeypatch.setattr(clock, "_read_version", blip)
    assert await clock.refresh_if_stale(config) is False
    assert clock.registry_status()["registry_error_code"] == "db_unavailable"

    monkeypatch.setattr(clock, "_read_version", real_read)
    await clock.refresh_if_stale(config)
    assert clock.registry_status()["registry_error_code"] == "mode_default_missing"


@pytest.mark.asyncio
async def test_startup_seed_failure_is_retried_until_the_roster_lands(db, clock_app, tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """启动期 seed 可能失败过（当时库不可用）：时钟发现没 seed 就补种一次，不让运行时永远停在 yaml 基线。"""
    raw = {"models": [_model("m-a", "up-a")]}
    config = _config(raw)
    set_app_config(config)
    # 补种读的是配置文件里的原始 yaml（保持 ``$ENV`` 引用形态）：指到一份临时的
    config_file = tmp_path / "config.yaml"
    config_file.write_text(yaml.safe_dump(raw), encoding="utf-8")
    monkeypatch.setenv("DEER_FLOW_CONFIG_PATH", str(config_file))

    await clock.start_registry_clock(clock_app, config)

    assert clock.registry_source() == "db"
    assert _live_names() == ["m-a"]
    assert (await ModelConfigStore(db).registry_summary())["seeded"] is True


@pytest.mark.asyncio
async def test_a_seed_that_fails_transiently_is_retried_on_the_next_cycle(db, clock_app, fast_poll: None, tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """补种那一下库正好不可用：``seed_on_startup`` 自己吞掉异常、只记日志，名册仍是「没 seed」。

    ``not_seeded`` 是「seed 还没落库」而不是数据坏了：库恢复后下个周期要接着补种并解除 degraded，不能等库里下一次
    写入（版本戳）或管理员改 config.yaml 才恢复——那期间运行时一直停在 yaml 基线。"""
    raw = {"models": [_model("m-a", "up-a")]}
    config = _config(raw)
    set_app_config(config)
    config_file = tmp_path / "config.yaml"
    config_file.write_text(yaml.safe_dump(raw), encoding="utf-8")
    monkeypatch.setenv("DEER_FLOW_CONFIG_PATH", str(config_file))
    real_seed = clock.seed_on_startup
    attempts = {"count": 0}

    async def flaky_seed(seed_config):
        attempts["count"] += 1
        if attempts["count"] == 1:
            return None  # 库正好抖了一下
        return await real_seed(seed_config)

    monkeypatch.setattr(clock, "seed_on_startup", flaky_seed)

    await clock.start_registry_clock(clock_app, config)

    assert clock.registry_source() == "yaml-degraded"
    assert clock.registry_status()["registry_error_code"] == "not_seeded"
    assert await _wait_until(lambda: clock.registry_source() == "db"), "库恢复后下个周期自动补种并解除 degraded"
    assert clock.registry_status()["registry_error"] is None
    assert _live_names() == ["m-a"]
    assert (await ModelConfigStore(db).registry_summary())["seeded"] is True
    assert attempts["count"] >= 2, "补种重试过"


@pytest.mark.asyncio
async def test_a_seed_that_keeps_failing_is_retried_on_a_backoff_not_every_cycle(db, clock_app, fast_poll: None, tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """seed 每次都失败（确定性故障，比如唯一索引冲突）时不能每个轮询周期都跑一遍「物化 + 整个 seed 写事务 + 再物化」。

    版本戳没变就按退避间隔重试；退避到期后接着试，直到恢复。"""
    raw = {"models": [_model("m-a", "up-a")]}
    config = _config(raw)
    set_app_config(config)
    config_file = tmp_path / "config.yaml"
    config_file.write_text(yaml.safe_dump(raw), encoding="utf-8")
    monkeypatch.setenv("DEER_FLOW_CONFIG_PATH", str(config_file))
    monkeypatch.setattr(clock, "_TRANSIENT_RETRY_SECONDS", 0.5, raising=False)
    attempts = {"count": 0}

    async def failing_seed(seed_config):
        attempts["count"] += 1

    monkeypatch.setattr(clock, "seed_on_startup", failing_seed)

    await clock.start_registry_clock(clock_app, config)
    assert attempts["count"] == 1, "首版构建时补种一次"

    await asyncio.sleep(0.15)  # 首轮轮询（50ms）立刻重试一次：启动那一下可能只是库抖了
    first = attempts["count"]
    assert first <= 2, f"启动失败后立刻重试一次就够，实际补种了 {first} 次"
    await asyncio.sleep(0.15)  # 又 3 个轮询周期过去，仍在退避窗口内
    assert attempts["count"] == first, f"退避窗口内不应每个周期都重试，实际补种了 {attempts['count']} 次"
    assert clock.registry_status()["registry_error_code"] == "not_seeded"

    assert await _wait_until(lambda: attempts["count"] > first), "退避到期后接着重试"


@pytest.mark.asyncio
async def test_a_new_version_stamp_retries_a_transient_failure_without_waiting_for_the_backoff(db, clock_app, fast_poll: None, tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """退避只针对「版本戳没变」的原地重试：有人写库抬了版本戳就立刻试，不等退避到期。"""
    raw = {"models": [_model("m-a", "up-a")]}
    config = _config(raw)
    set_app_config(config)
    config_file = tmp_path / "config.yaml"
    config_file.write_text(yaml.safe_dump(raw), encoding="utf-8")
    monkeypatch.setenv("DEER_FLOW_CONFIG_PATH", str(config_file))
    monkeypatch.setattr(clock, "_TRANSIENT_RETRY_SECONDS", 30.0, raising=False)
    attempts = {"count": 0}

    async def failing_seed(seed_config):
        attempts["count"] += 1

    async def bumped_read(session_factory):
        return 99

    monkeypatch.setattr(clock, "seed_on_startup", failing_seed)

    await clock.start_registry_clock(clock_app, config)
    assert attempts["count"] == 1
    monkeypatch.setattr(clock, "_read_version", bumped_read)

    assert await _wait_until(lambda: attempts["count"] >= 2, timeout=1.0), "版本戳变了就立刻重试，不等 30 秒退避"


@pytest.mark.asyncio
async def test_yaml_switch_keeps_the_yaml_roster_and_starts_no_poller(db, clock_app, monkeypatch: pytest.MonkeyPatch) -> None:
    """部署方显式回滚：名册 = yaml、不起轮询、不带 degraded 标记（那是选择，不是故障）。"""
    monkeypatch.setenv("MODEL_REGISTRY_SOURCE", "yaml")
    store = ModelConfigStore(db)
    config = await _seeded(store, {"models": [_model("m-a", "up-a"), _model("m-b", "up-b")]})
    await _add_llm(store, "m-db")
    set_app_config(config)

    await clock.start_registry_clock(clock_app, config)

    assert clock.registry_source() == "yaml"
    assert _live_names() == ["m-a", "m-b"]
    assert getattr(clock_app.state, "model_registry_task", None) is None
    assert clock.registry_status()["registry_error"] is None


@pytest.mark.asyncio
async def test_unknown_switch_value_falls_back_to_db_with_a_warning(db, clock_app, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setenv("MODEL_REGISTRY_SOURCE", "whatever")
    config = await _seeded(ModelConfigStore(db), {"models": [_model("m-a", "up-a")]})
    set_app_config(config)

    with caplog.at_level(logging.WARNING, logger="app.gateway.model_config.registry_clock"):
        await clock.start_registry_clock(clock_app, config)

    assert clock.registry_source() == "db"
    assert any("MODEL_REGISTRY_SOURCE" in record.getMessage() for record in caplog.records)


@pytest.mark.asyncio
async def test_no_sql_backend_means_yaml_not_degraded(yaml_key_env: str, clock_app) -> None:
    await close_engine()
    assert get_session_factory() is None
    set_app_config(_config({"models": [_model("m-a", "up-a")]}))

    await clock.start_registry_clock(clock_app, get_app_config())

    assert clock.registry_source() == "yaml"
    assert getattr(clock_app.state, "model_registry_task", None) is None
    assert clock.registry_status()["registry_error"] is None


@pytest.mark.asyncio
async def test_overlay_is_cached_per_baseline_and_snapshot(db, clock_app) -> None:
    """读侧每次 ``get_app_config`` 都过 overlay：同一份（基线, 快照）只覆一次，返回同一个对象。"""
    store = ModelConfigStore(db)
    config = await _seeded(store, {"models": [_model("m-a", "up-a")]})
    set_app_config(config)
    await clock.start_registry_clock(clock_app, config)

    first = get_app_config()
    assert get_app_config() is first

    await _add_llm(store, "m-db")
    await clock.refresh_if_stale(config)

    again = get_app_config()
    assert again is not first and [model.name for model in again.models] == ["m-a", "m-db"]


@pytest.mark.asyncio
async def test_media_restart_pending_flips_when_video_gen_drifts_from_the_startup_snapshot(db, clock_app, fast_poll: None, yaml_key_env: str) -> None:
    store = ModelConfigStore(db)
    config = await _seeded(store, {"models": [_model("m-a", "up-a")], "video_gen": _VIDEO_GEN})
    set_app_config(config)
    await clock.start_registry_clock(clock_app, config)
    assert clock.registry_status()["media_restart_pending"] is False

    channel = await store.create_channel(name="qihu-media", protocol_family="qihu_unified", preset="qihu", base_url="https://api.360.cn")
    await store.add_credential(channel["id"], source="env", env_var="QIHU_TEST_KEY")
    await store.create_binding(channel_id=channel["id"], capability="image", name="360 image", upstream_model="openai/gpt-image-2", params={"provider": "gpt-image-2"})

    assert await _wait_until(lambda: clock.registry_status()["media_restart_pending"] is True), "生图 / 生视频沿用启动快照：与启动时不一致就是「待重启」"
    assert clock.video_gen_overrides() == {}, "启动时的覆盖不随后续改动变，重启才生效"


@pytest.mark.asyncio
async def test_stop_removes_the_overlay_and_the_poller(db, clock_app) -> None:
    config = await _seeded(ModelConfigStore(db), {"models": [_model("m-a", "up-a")]})
    set_app_config(config)
    await clock.start_registry_clock(clock_app, config)
    task = getattr(clock_app.state, "model_registry_task", None)
    assert task is not None and not task.done()

    await clock.stop_registry_clock(clock_app)

    assert task.done()
    assert getattr(clock_app.state, "model_registry_task", None) is None
    assert clock.registry_source() == "yaml"
    assert _live_names() == ["m-a"], "停机后 overlay 摘掉：读侧回到未覆写的那一份"
