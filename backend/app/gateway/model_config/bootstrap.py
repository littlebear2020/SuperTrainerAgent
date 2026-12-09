"""启动期接线：首启把 yaml 名册 seed 进库，以及运行时名册来源的对外口径。

lifespan 只调 :func:`seed_on_startup`。seed 失败**不阻断启动**：管理页还能进，下次启动会重试
（seed 标记只在整批落库的同一事务里打，失败即回滚、标记不落）。
"""

from __future__ import annotations

import logging

from app.gateway.model_config.store import ModelConfigStore, SeedReport
from deerflow.config.app_config import AppConfig

logger = logging.getLogger(__name__)

#: 运行时名册来源三态（计划「运行时物化」）：db = 库快照；yaml = 部署方显式回滚（非故障）；
#: yaml-degraded = 库快照构建失败的降级态。取值与 ``routers/models.py`` 的 ``registry_source`` 一致。
#: ``REGISTRY_SOURCE_DEGRADED`` 由 ``registry_clock`` 在判断三态时引用。
REGISTRY_SOURCE_DB = "db"
REGISTRY_SOURCE_YAML = "yaml"
REGISTRY_SOURCE_DEGRADED = "yaml-degraded"


def registry_source() -> str:
    """运行时名册此刻读的是哪里。状态由名册时钟（批次 1b 的 ``registry_clock``）持有；时钟没起过时是 yaml——那不是故障。"""
    from app.gateway.model_config.registry_clock import registry_source as live_registry_source

    return live_registry_source()


async def seed_on_startup(config: AppConfig | None) -> SeedReport | None:
    """首次启动 seed 一次 yaml 名册（幂等）；没有 SQL 后端或出错时返回 None，只记日志。"""
    from deerflow.persistence.engine import get_session_factory

    session_factory = get_session_factory()
    if session_factory is None:
        logger.info("model-config seed skipped: no SQL database backend")
        return None
    try:
        report = await ModelConfigStore(session_factory).seed_if_needed(config=config)
    except Exception:
        logger.exception("model-config seed failed (non-fatal); it will be retried on the next startup, and by the registry clock while the roster is still unseeded")
        return None
    if not report.seeded:
        return report
    logger.info("model-config seeded from config.yaml: %d model(s), %d channel(s), %d binding(s)", report.models, report.channels, report.bindings)
    for warning in report.warnings:
        logger.warning("model-config seed: %s", warning)
    return report


__all__ = ["REGISTRY_SOURCE_DB", "REGISTRY_SOURCE_DEGRADED", "REGISTRY_SOURCE_YAML", "registry_source", "seed_on_startup"]
