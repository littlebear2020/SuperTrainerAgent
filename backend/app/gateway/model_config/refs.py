"""模型名引用点枚举：停用某条 LLM 绑定前列出还有谁在用它。

引用面 = 计划「评审没点到、核实中发现的缺口」与复审 #6 核出的 10 处字段 + 6 个 seed agent
+ ``mode_defaults``。凡被其中任何一处引用的模型都**不能停用**——停用后 ``AppConfig`` 的
加载期校验（``validate_mode_defaults``）会直接抛错，或运行期 ``create_chat_model`` 找不到模型。

三套「按 agent 指定模型」的入口彼此独立，都要覆盖：子代理（覆盖 ``subagents.agents.*.model``
与自定义子代理 ``subagents.custom_agents.*.model``）、ACP agent（``acp_agents.*.model``）、
受管 agent（``.deer-flow/agents/*/config.yaml`` 的 ``model``）。
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from app.gateway.seed import SEED_DIR
from deerflow.config.acp_config import get_acp_agents
from deerflow.config.agents_config import list_custom_agents
from deerflow.config.app_config import AppConfig

#: 子代理的「跟随父级」哨兵值，不是对某个模型的引用。
INHERIT = "inherit"

# (对外字段路径, 配置段名, 段内属性名, 出处)
_SCALAR_FIELDS: tuple[tuple[str, str, str, str], ...] = (
    ("title.model_name", "title", "model_name", "config.yaml title 段"),
    ("summarization.model_name", "summarization", "model_name", "config.yaml summarization 段"),
    ("memory.model_name", "memory", "model_name", "config.yaml memory 段"),
    ("skill_evolution.moderation_model_name", "skill_evolution", "moderation_model_name", "config.yaml skill_evolution 段"),
)
_VIDEO_GEN_FIELDS: tuple[str, ...] = ("script_model", "shot_table_model", "subtitle_llm_model")


@dataclass(frozen=True)
class ModelReference:
    """一处引用：``field`` 是可定位的路径（如 ``mode_defaults.standard``），``source`` 是给人看的出处。"""

    field: str
    model: str
    source: str

    def as_dict(self) -> dict[str, str]:
        return {"field": self.field, "model": self.model, "source": self.source}


def _section(config: AppConfig, name: str) -> dict[str, Any]:
    """配置里的一段：pydantic 模型或裸 dict 都可能（``video_gen`` / ``acp_agents`` 是 extra 键）。"""
    raw = getattr(config, name, None)
    if raw is None:
        return {}
    if hasattr(raw, "model_dump"):
        return raw.model_dump()
    return raw if isinstance(raw, dict) else {}


def _builtin_subagents() -> dict[str, Any]:
    """内置子代理定义（代码里的，不在配置文件里）。

    **延迟导入，且先从 ``deerflow.agents`` 这头进。** ``deerflow.subagents`` 与 ``deerflow.agents`` /
    ``deerflow.tools`` 之间有环状导入：从 ``deerflow.subagents`` 这头先进去，会在 ``task_tool`` 处撞上
    「partially initialized」。写在本模块的导入期的话，谁先 import 本模块谁踩雷——裸解释器里
    ``import app.gateway.app`` 会直接失败（测试 conftest 用桩替掉了 ``deerflow.subagents.executor``，
    把这个问题盖住了）。从 ``deerflow.agents`` 进是已验证可解的入口。
    """
    # 第一行只为把环上的模块按能解开的顺序加载完；两行顺序敏感，不要调换
    import deerflow.agents  # noqa: F401
    from deerflow.subagents.builtins import BUILTIN_SUBAGENTS

    return BUILTIN_SUBAGENTS


def _seed_agent_models(seed_dir: Path | None = None) -> list[tuple[str, str | None]]:
    """``seed/agents/*/config.yaml`` 的 ``model``（源文件，不是运行态副本）。"""
    seed_dir = SEED_DIR if seed_dir is None else seed_dir
    out: list[tuple[str, str | None]] = []
    if not seed_dir.is_dir():
        return out
    for entry in sorted(seed_dir.iterdir()):
        config_file = entry / "config.yaml"
        if not entry.is_dir() or not config_file.exists():
            continue
        try:
            data = yaml.safe_load(config_file.read_text(encoding="utf-8"))
        # 读不出来（权限 / 编码）或不是合法 yaml 的那一个跳过：守卫枚举的是源文件，不能因一个坏文件整体失败
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            continue
        if not isinstance(data, dict):
            continue
        out.append((entry.name, data.get("model")))
    return out


def iter_model_references(config: AppConfig | None) -> Iterator[ModelReference]:
    """列出 ``config`` 里所有「把某个名字当模型名用」的地方：不去重、不按名字过滤。"""
    if config is None:
        return
    refs: list[ModelReference] = []

    for mode, name in (config.mode_defaults or {}).items():
        if name:
            refs.append(ModelReference(f"mode_defaults.{mode}", name, "config.yaml mode_defaults 段"))

    for field, section, attr, source in _SCALAR_FIELDS:
        model = getattr(getattr(config, section, None), attr, None)
        if model:
            refs.append(ModelReference(field, model, source))

    video_gen = _section(config, "video_gen")
    for key in _VIDEO_GEN_FIELDS:
        if video_gen.get(key):
            refs.append(ModelReference(f"video_gen.{key}", video_gen[key], "config.yaml video_gen 段"))

    for agent_name, override in sorted((getattr(config.subagents, "agents", None) or {}).items()):
        model = getattr(override, "model", None)
        if model and model != INHERIT:
            refs.append(ModelReference(f"subagents.{agent_name}.model", model, "config.yaml subagents 段"))

    # 自定义子代理（config.yaml 的 subagents.custom_agents）自带 model：非 inherit 时运行期进 create_chat_model，
    # 停用后同样会找不到模型——漏了它就是「守卫放行、运行时才炸」
    for agent_name, custom in sorted((getattr(config.subagents, "custom_agents", None) or {}).items()):
        model = getattr(custom, "model", None)
        if model and model != INHERIT:
            refs.append(ModelReference(f"subagents.custom_agents.{agent_name}.model", model, "config.yaml subagents.custom_agents 段"))

    for agent_name, spec in sorted(_builtin_subagents().items()):
        model = getattr(spec, "model", None)
        if model and model != INHERIT:
            refs.append(ModelReference(f"subagents.builtin.{agent_name}.model", model, "内置子代理定义（代码）"))

    for agent_name, agent_cfg in sorted(_section(config, "acp_agents").items()):
        model = agent_cfg.get("model") if isinstance(agent_cfg, dict) else getattr(agent_cfg, "model", None)
        if model:
            refs.append(ModelReference(f"acp.{agent_name}.model", model, "config.yaml acp_agents 段"))
    # 配置加载时 acp_agents 已灌进单例；直接传入的 AppConfig（未走 from_file）只能读 extra 键，
    # 走过 from_file 的则两边同值。单例里有而 config 上没有的也要算。
    seen_acp = {ref.field for ref in refs if ref.field.startswith("acp.")}
    for agent_name, agent_cfg in sorted(get_acp_agents().items()):
        field = f"acp.{agent_name}.model"
        model = getattr(agent_cfg, "model", None)
        if field not in seen_acp and model:
            refs.append(ModelReference(field, model, "config.yaml acp_agents 段"))

    try:
        managed = list_custom_agents()
    except Exception:  # agents 目录缺失 / 配置损坏不该让停用守卫整个失效
        managed = []
    for agent_cfg in managed:
        model = getattr(agent_cfg, "model", None)
        if model:
            refs.append(ModelReference(f"agent.{agent_cfg.name}.model", model, "受管 agent（.deer-flow/agents）"))

    for agent_name, model in _seed_agent_models():
        if model:
            refs.append(ModelReference(f"seed_agent.{agent_name}.model", model, "seed/agents 预置 agent"))

    yield from refs


def find_model_references(model_name: str, config: AppConfig | None = None) -> list[ModelReference]:
    """列出 ``config`` 里所有把 ``model_name`` 当模型名用的地方；没有引用返回空列表。"""
    if not model_name:
        return []
    return [reference for reference in iter_model_references(config) if reference.model == model_name]


def referenced_model_names(config: AppConfig | None) -> dict[str, list[ModelReference]]:
    """引用目标 → 引用点。物化名册时用来核对每个被引用的模型是否还在运行时名册里。"""
    grouped: dict[str, list[ModelReference]] = {}
    for reference in iter_model_references(config):
        grouped.setdefault(reference.model, []).append(reference)
    return grouped


def describe_references(refs: list[ModelReference], *, action: str = "停用") -> str:
    """给 422 响应用的一句话：列出引用点，要求先改引用再做这件事（默认是停用，改名也用它）。"""
    if not refs:
        return ""
    shown = "、".join(ref.field for ref in refs[:8])
    more = f" 等 {len(refs)} 处" if len(refs) > 8 else ""
    return f"该模型仍被引用（{shown}{more}），请先把引用改到其他模型再{action}。"
