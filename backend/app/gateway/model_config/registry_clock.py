"""名册时钟：lifespan 里先 await 首版库快照，再起周期轮询；版本戳变了就重建快照并原子替换。

读侧（``deerflow.config.registry_overlay`` 的 overlay provider 与回退解析器）只读这里持有的**不可变快照**，
永不触库、永不 await；快照的构建与替换只发生在这里：

- 首版在 ``yield`` 之前 await 完成：lifespan 返回后第一个请求拿到的就是库名册，不依赖轮询时序。
- 之后每 ≤3 秒只读一次 ``model_registry_meta.registry_version``（单行、毫秒级），变了才重建。
- 构建失败不抛：从未成功过 → 显式进入 degraded（``yaml-degraded``），服务 yaml 基线；已有上一份 → 继续服务
  上一份。两种情况都把原因摆到 :func:`registry_status` 给管理页。**不选择「启动失败」**——模型配置是管理员要在
  界面里修的东西，启动即 raise 会把管理员锁在外面。
- ``MODEL_REGISTRY_SOURCE=yaml``：不起轮询、不叠 overlay，名册恒为 yaml 基线且不带 degraded 标记
  （部署方的显式回滚，不是故障）。
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.gateway.model_config.bootstrap import REGISTRY_SOURCE_DB, REGISTRY_SOURCE_DEGRADED, REGISTRY_SOURCE_YAML, seed_on_startup
from app.gateway.model_config.materialize import DispatchTarget, RegistryBuildError, RegistrySnapshot, build_registry_snapshot
from deerflow.config.app_config import AppConfig, get_app_config
from deerflow.config.registry_overlay import clear_fallback_resolver, clear_overlay_provider, clear_tool_provider, set_fallback_resolver, set_overlay_provider, set_tool_provider
from deerflow.persistence.model_channel.model import REGISTRY_VERSION_KEY, ModelRegistryMetaRow

logger = logging.getLogger(__name__)

#: 轮询周期（计划：≤3 秒）
POLL_SECONDS = 3.0
#: 部署侧回滚开关：``yaml`` = 名册恒为 config.yaml 基线
REGISTRY_SOURCE_ENV = "MODEL_REGISTRY_SOURCE"
_TASK_ATTR = "model_registry_task"
#: 这些失败是基础设施抖动（库不可用、seed 还没落库之类）：同一个版本戳下也要接着试，直到恢复。
#: ``not_seeded`` 在这里是因为补种那一下库可能正好不可用（``seed_on_startup`` 自己吞掉异常、只记日志），
#: 库恢复后下个周期就该补种成功——把它当成数据性的失败会让运行时一直停在 yaml 基线，直到库里下一次写入。
_TRANSIENT_CODES = frozenset({"build_failed", "db_unavailable", "not_seeded"})
#: 瞬态失败在版本戳没变时的重试间隔。seed 每次都失败（唯一索引冲突这类确定性故障）时，每个轮询周期都跑一遍
#: 「物化 + 整个 seed 写事务 + 再物化」是白烧；版本戳变了（有人写库）则立刻试，不等退避。
_TRANSIENT_RETRY_SECONDS = 30.0
#: 给管理页的失败原因上限：基础设施异常的正文常带 SQL 片段与库地址，只回首行、超长截断；原文留在日志里
PUBLIC_ERROR_LIMIT = 200


@dataclass
class _RegistryState:
    started: bool = False
    source: str = REGISTRY_SOURCE_DB
    #: 当前生效的不可变快照；None = 这个进程还没成功构建过
    snapshot: RegistrySnapshot | None = None
    #: 最近一次构建失败的 code 与说明；成功后清空
    error_code: str | None = None
    error: str | None = None
    #: 上一次「有定论」的构建对应的版本戳：数据性的失败在同一版本戳下重试也是一样的结果，不反复试
    attempted_version: int | None = None
    #: 上一次瞬态失败时看到的版本戳，与「下次可重试的时刻」（单调钟）：版本戳没变就按 _TRANSIENT_RETRY_SECONDS 退避
    transient_version: int | None = None
    retry_not_before: float = 0.0
    #: 上一次构建对着哪一份生效配置（yaml 热重载后换人）：失败原因出在 yaml 上时，改完 yaml 要能触发重试
    attempted_config: AppConfig | None = None
    #: 进程启动那一刻物化出的生图 / 生视频字段：provider registry 叠的是它，之后不随库变（要重启才生效）
    startup_video_gen: dict[str, Any] = field(default_factory=dict)
    #: overlay 的单条缓存：(基线配置, 快照, 覆写结果)。强引用着基线对象，它的 id 不会被别的对象复用
    cache: tuple[AppConfig, RegistrySnapshot, AppConfig] | None = None


_state = _RegistryState()


# ── 读侧：只读状态，永不触库 ─────────────────────────────────────────────────


def registry_source() -> str:
    """三态：``db`` = 库快照；``yaml`` = 时钟没起过、没接 SQL 后端、或部署方显式回滚；``yaml-degraded`` = 起了但从未构建成功。"""
    if not _state.started or _state.source == REGISTRY_SOURCE_YAML:
        return REGISTRY_SOURCE_YAML
    return REGISTRY_SOURCE_DB if _state.snapshot is not None else REGISTRY_SOURCE_DEGRADED


def media_restart_pending() -> bool:
    """当前快照的生图 / 生视频字段与进程启动时不一致：沿用启动快照，要重启才生效。"""
    snapshot = _state.snapshot
    return snapshot is not None and dict(snapshot.video_gen) != _state.startup_video_gen


def _public_reason(message: str | None) -> str | None:
    if not message:
        return message
    first_line = message.splitlines()[0].strip()
    return first_line if len(first_line) <= PUBLIC_ERROR_LIMIT else first_line[: PUBLIC_ERROR_LIMIT - 1] + "…"


def registry_status() -> dict[str, Any]:
    """给管理页的名册状态：来源、最近一次构建失败的原因、待重启、物化时跳过了什么。"""
    snapshot = _state.snapshot
    return {
        "registry_source": registry_source(),
        "registry_error": _public_reason(_state.error),
        "registry_error_code": _state.error_code,
        "media_restart_pending": media_restart_pending(),
        "materialize_warnings": list(snapshot.warnings) if snapshot is not None else [],
    }


def video_gen_overrides() -> dict[str, Any]:
    """lifespan 构建 provider registry 时叠到 yaml ``video_gen`` 段上的字段（= 启动那一刻的物化结果）。"""
    return dict(_state.startup_video_gen)


def _overlay_provider(config: AppConfig) -> AppConfig | None:
    snapshot = _state.snapshot
    if snapshot is None or not _state.started or _state.source != REGISTRY_SOURCE_DB:
        return None
    cached = _state.cache
    if cached is not None and cached[0] is config and cached[1] is snapshot:
        return cached[2]
    # 每次给一份新的 list：调用方改自己拿到的名册，不会波及快照
    overlaid = config.model_copy(update={"models": list(snapshot.models)})
    _state.cache = (config, snapshot, overlaid)
    return overlaid


def capability_targets(capability: str) -> tuple[DispatchTarget, ...]:
    """某能力当前生效的分发目标（按优先级）。没有快照时为空：yaml 模式不起时钟、degraded 还没建成过，
    这两种形态下都没有快照，分发工具也就不挂载。"""
    snapshot = _state.snapshot
    return snapshot.capabilities.get(capability, ()) if snapshot is not None else ()


def _fallback_resolver(name: str) -> str | None:
    snapshot = _state.snapshot
    return snapshot.fallbacks.get(name) if snapshot is not None else None


def _registry_tools(groups: list[str] | None):
    """harness 工具挂载点的清单。延迟导入：``tools`` → ``dispatch`` → 本模块，模块级互相引用会绕成环。"""
    from app.gateway.model_config.tools import registry_tools

    return registry_tools(groups)


def reset_registry_state() -> None:
    """清空进程内的名册状态，并摘掉 overlay、回退解析器与工具清单（停机时调用）。"""
    global _state
    _state = _RegistryState()
    clear_overlay_provider()
    clear_fallback_resolver()
    clear_tool_provider()


# ── 写侧：构建与替换快照 ─────────────────────────────────────────────────────


def _source_setting() -> str:
    value = os.getenv(REGISTRY_SOURCE_ENV, "").strip().lower()
    if not value or value == REGISTRY_SOURCE_DB:
        return REGISTRY_SOURCE_DB
    if value == REGISTRY_SOURCE_YAML:
        return REGISTRY_SOURCE_YAML
    logger.warning("model-config registry: %s=%r 不认识，只支持 db / yaml，按 db 处理", REGISTRY_SOURCE_ENV, value)
    return REGISTRY_SOURCE_DB


def _baseline(startup_config: AppConfig) -> AppConfig:
    """物化用的 yaml 基线：其余配置段取当前生效的（yaml 热重载后的新值），名册条目取启动时的 yaml 名册。"""
    current = get_app_config()
    if _state.snapshot is None:
        return current  # 还没有快照：读侧拿到的就是基线本身
    return current.model_copy(update={"models": list(startup_config.models)})


async def _read_version(session_factory: async_sessionmaker[AsyncSession]) -> int:
    async with session_factory() as session:
        row = await session.get(ModelRegistryMetaRow, REGISTRY_VERSION_KEY)
        return int(row.int_value) if row is not None else 0


async def _build(session_factory: async_sessionmaker[AsyncSession], baseline: AppConfig) -> RegistrySnapshot:
    try:
        return await build_registry_snapshot(
            session_factory,
            baseline,
        )
    except RegistryBuildError as exc:
        if exc.code != "not_seeded":
            raise
    # 库从没导入过名册：启动期的 seed 可能失败过（当时库不可用）。补种一次再建，运行时才不会永远停在 yaml 基线
    await seed_on_startup(baseline)
    return await build_registry_snapshot(
        session_factory,
        baseline,
    )


def _record_failure(code: str, message: str) -> None:
    if message == _state.error:
        return  # 同一个故障持续存在时不刷屏
    _state.error_code, _state.error = code, message
    if _state.snapshot is None:
        logger.error("model-config registry: 库快照构建失败（%s），运行时先服务 config.yaml 基线：%s", code, message)
    else:
        logger.error("model-config registry: 名册重建失败（%s），继续用上一份快照（version=%s）：%s", code, _state.snapshot.version, message)


async def _rebuild(startup_config: AppConfig, *, first: bool) -> bool:
    """重建一次快照：成功返回 True 并原子替换引用；失败不抛，返回 False。"""
    from deerflow.persistence.engine import get_session_factory

    session_factory = get_session_factory()
    if session_factory is None:
        return False
    try:
        snapshot = await _build(session_factory, _baseline(startup_config))
    except asyncio.CancelledError:
        raise
    except RegistryBuildError as exc:
        # 数据性的失败（没有系统默认、引用悬空…）：同一个版本戳下重试也是一样的结果，等下一次写再试
        try:
            _state.attempted_version = await _read_version(session_factory)
        except asyncio.CancelledError:
            raise
        except Exception:
            _state.attempted_version = None
        _state.attempted_config = get_app_config()
        _record_failure(exc.code, str(exc))
        return False
    except Exception as exc:
        # 基础设施抖动（库不可用…）：不记版本戳，下个周期接着试
        _record_failure("build_failed", f"{type(exc).__name__}: {exc}")
        return False

    previous, had_error = _state.snapshot, _state.error
    # 原子替换引用：读侧要么看到整份旧快照、要么看到整份新的
    _state.snapshot = snapshot
    _state.error = _state.error_code = None
    _state.attempted_version = snapshot.version
    _state.attempted_config = get_app_config()
    if first:
        _state.startup_video_gen = dict(snapshot.video_gen)
    if previous is None:
        logger.info("model-config registry: 运行时名册取自数据库（%d 个对话模型，version=%d）", len(snapshot.models), snapshot.version)
    elif previous.version != snapshot.version:
        logger.info("model-config registry: 名册已更新（version %d → %d）", previous.version, snapshot.version)
    elif had_error:
        logger.info("model-config registry: 名册构建已恢复（version=%d）", snapshot.version)
    for warning in snapshot.warnings:
        logger.warning("model-config registry: %s", warning)
    return True


async def refresh_if_stale(startup_config: AppConfig) -> bool:
    """版本戳与上一次有定论的构建不同（或上次是基础设施抖动）才重建；返回这次是否重建了。

    瞬态失败在版本戳没变时按 ``_TRANSIENT_RETRY_SECONDS`` 退避，不每个轮询周期都重试。
    """
    from deerflow.persistence.engine import get_session_factory

    session_factory = get_session_factory()
    if session_factory is None or _state.source != REGISTRY_SOURCE_DB:
        return False
    try:
        version = await _read_version(session_factory)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        # 库不可用：上一份快照继续服务；从没成功过的话维持 degraded
        _record_failure("db_unavailable", f"{type(exc).__name__}: {exc}")
        return False
    # 版本戳没变就不重建，除非上次是基础设施抖动，或者失败后 yaml 改过了——数据性的失败（mode_defaults 指不到
    # 模型之类）可能出在 yaml 上，管理员改完 config.yaml 也要能恢复，不能等到库里下一次写入
    if version == _state.attempted_version and (_state.error is None or (_state.error_code not in _TRANSIENT_CODES and get_app_config() is _state.attempted_config)):
        return False
    if _state.error_code in _TRANSIENT_CODES and version == _state.transient_version and time.monotonic() < _state.retry_not_before:
        return False
    rebuilt = await _rebuild(startup_config, first=False)
    if not rebuilt and _state.error_code in _TRANSIENT_CODES:
        _state.transient_version, _state.retry_not_before = version, time.monotonic() + _TRANSIENT_RETRY_SECONDS
    return rebuilt


async def _poll_loop(startup_config: AppConfig) -> None:
    while True:
        await asyncio.sleep(POLL_SECONDS)
        try:
            await refresh_if_stale(startup_config)
        except asyncio.CancelledError:
            raise
        except Exception:
            # 轮询任务不能死：读不到版本戳、构建出错都已在里面记下，这里只兜住意料之外的
            logger.exception("model-config registry: 轮询出错，下个周期继续")


# ── lifespan 接线 ───────────────────────────────────────────────────────────


async def start_registry_clock(app: FastAPI, startup_config: AppConfig) -> None:
    """lifespan 在 ``yield`` 之前 await：注入 overlay、回退解析器与工具清单 → await 首版快照 → 起周期轮询。

    首版构建失败不会抛：进入 degraded、服务 yaml 基线，轮询继续重试。
    """
    from deerflow.persistence.engine import get_session_factory

    _state.started = True
    _state.source = _source_setting()
    set_overlay_provider(_overlay_provider)
    set_fallback_resolver(_fallback_resolver)
    set_tool_provider(_registry_tools)
    if _state.source == REGISTRY_SOURCE_YAML:
        logger.info("model-config registry: %s=yaml，名册取 config.yaml 基线，不起轮询", REGISTRY_SOURCE_ENV)
        return
    if get_session_factory() is None:
        # 没接 SQL 后端：管理台本身不可用，名册只能是 yaml。这是部署形态，不是故障，不带 degraded 标记
        _state.source = REGISTRY_SOURCE_YAML
        logger.info("model-config registry: 没有 SQL 数据库后端，名册取 config.yaml 基线")
        return
    await _rebuild(startup_config, first=True)
    task = asyncio.create_task(_poll_loop(startup_config), name="model-registry-clock")
    setattr(app.state, _TASK_ATTR, task)


async def stop_registry_clock(app: FastAPI) -> None:
    """停掉轮询并摘掉 overlay（对称停止；从没启动过时是空操作）。"""
    task = getattr(app.state, _TASK_ATTR, None)
    if task is not None:
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001 — shutdown must proceed
            pass
        setattr(app.state, _TASK_ATTR, None)
        logger.info("model-config registry clock stopped")
    reset_registry_state()


__all__ = [
    "POLL_SECONDS",
    "PUBLIC_ERROR_LIMIT",
    "REGISTRY_SOURCE_ENV",
    "capability_targets",
    "media_restart_pending",
    "refresh_if_stale",
    "registry_source",
    "registry_status",
    "reset_registry_state",
    "start_registry_clock",
    "stop_registry_clock",
    "video_gen_overrides",
]
