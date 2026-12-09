"""模型名引用点枚举（model-config 批次 1a）：停用守卫的枚举依据。

对应计划验证清单「停用被 summarization.model_name / mode_defaults 引用的模型 → 拒绝并给出引用点」
的枚举一半；HTTP 层的拒绝在 ``tests/test_admin_model_config_router.py``。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.gateway.model_config import refs as mod
from app.gateway.model_config.refs import describe_references, find_model_references
from deerflow.config.agents_config import AgentConfig
from deerflow.config.app_config import AppConfig
from deerflow.config.model_config import ModelConfig
from deerflow.config.sandbox_config import SandboxConfig


def _config(**extra) -> AppConfig:
    return AppConfig(sandbox=SandboxConfig(use="local"), **extra)


def _fields(found: list[mod.ModelReference]) -> list[str]:
    return sorted(ref.field for ref in found)


class TestScalarConfigFields:
    def test_mode_defaults(self) -> None:
        # mode_defaults 在加载期校验：默认模型必须存在且属于该模式
        config = _config(
            models=[ModelConfig(name="small", use="u", model="m", modes=["flash"]), ModelConfig(name="big", use="u", model="m", modes=["standard"])],
            mode_defaults={"flash": "small", "standard": "big"},
        )
        assert _fields(find_model_references("small", config)) == ["mode_defaults.flash"]
        assert _fields(find_model_references("big", config)) == ["mode_defaults.standard"]
        assert find_model_references("absent", config) == []

    def test_four_named_model_fields(self) -> None:
        config = _config(
            title={"model_name": "t-model"},
            summarization={"model_name": "s-model"},
            memory={"model_name": "m-model"},
            skill_evolution={"moderation_model_name": "mod-model"},
        )
        assert _fields(find_model_references("t-model", config)) == ["title.model_name"]
        assert _fields(find_model_references("s-model", config)) == ["summarization.model_name"]
        assert _fields(find_model_references("m-model", config)) == ["memory.model_name"]
        assert _fields(find_model_references("mod-model", config)) == ["skill_evolution.moderation_model_name"]

    def test_none_means_default_and_is_not_a_reference(self) -> None:
        config = _config(title={"model_name": None}, summarization={"model_name": None}, memory={"model_name": None})
        assert find_model_references("qwen3.8-flash", config) == []

    def test_video_gen_three_fields_as_dict_section(self) -> None:
        config = _config(video_gen={"script_model": "script-m", "shot_table_model": "shot-m", "subtitle_llm_model": "sub-m"})
        assert _fields(find_model_references("script-m", config)) == ["video_gen.script_model"]
        assert _fields(find_model_references("shot-m", config)) == ["video_gen.shot_table_model"]
        assert _fields(find_model_references("sub-m", config)) == ["video_gen.subtitle_llm_model"]

    def test_video_gen_section_as_model(self) -> None:
        from app.gateway.video_gen.config import VideoGenConfig

        config = _config(video_gen=VideoGenConfig(script_model="vg-m"))
        assert _fields(find_model_references("vg-m", config)) == ["video_gen.script_model"]
        # 默认值同样算引用：subtitle_llm_model 有出厂默认
        defaults = _config(video_gen=VideoGenConfig())
        assert _fields(find_model_references(VideoGenConfig().subtitle_llm_model, defaults)) == ["video_gen.subtitle_llm_model"]


class TestPerAgentEntryPoints:
    def test_subagent_override_and_inherit_sentinel(self) -> None:
        config = _config(subagents={"agents": {"researcher": {"model": "research-m"}, "writer": {"model": "inherit"}}})
        assert _fields(find_model_references("research-m", config)) == ["subagents.researcher.model"]
        assert find_model_references("inherit", config) == []

    def test_custom_subagent_pinned_model_counts(self) -> None:
        """``subagents.custom_agents.*.model`` 钉住的模型同样是引用点：运行期它会进 ``create_chat_model``。"""
        config = _config(
            subagents={
                "custom_agents": {
                    "analysis": {"description": "d", "system_prompt": "p", "model": "custom-m"},
                    "writer": {"description": "d", "system_prompt": "p", "model": "inherit"},
                }
            }
        )
        assert _fields(find_model_references("custom-m", config)) == ["subagents.custom_agents.analysis.model"]
        assert find_model_references("inherit", config) == []

    def test_referenced_model_names_covers_custom_subagents(self) -> None:
        """物化名册核对引用用的 ``referenced_model_names`` 与停用守卫看的是同一份枚举。"""
        from app.gateway.model_config.refs import referenced_model_names

        config = _config(subagents={"custom_agents": {"analysis": {"description": "d", "system_prompt": "p", "model": "custom-m"}}})
        grouped = referenced_model_names(config)
        assert _fields(grouped["custom-m"]) == ["subagents.custom_agents.analysis.model"]

    def test_builtin_subagent_pinned_model_counts(self, monkeypatch) -> None:
        monkeypatch.setattr(mod, "_builtin_subagents", lambda: {"general_purpose": SimpleNamespace(model="inherit"), "pinned": SimpleNamespace(model="pinned-m")})
        assert _fields(find_model_references("pinned-m", _config())) == ["subagents.builtin.pinned.model"]

    def test_builtin_subagents_in_repo_inherit(self) -> None:
        """仓内置子代理当前都是 inherit，不构成对任何模型的引用。"""
        assert all(getattr(spec, "model", None) == "inherit" for spec in mod._builtin_subagents().values())

    def test_acp_agents_from_config_extra_key(self) -> None:
        config = _config(acp_agents={"reviewer": {"model": "acp-m"}})
        assert _fields(find_model_references("acp-m", config)) == ["acp.reviewer.model"]

    def test_acp_agents_are_not_double_counted(self, monkeypatch) -> None:
        """走过 from_file 的配置：extra 键与单例同值，同一处引用只报一次。"""
        from deerflow.config import acp_config

        config = _config(acp_agents={"reviewer": {"model": "acp-m"}})
        previous = acp_config._acp_agents
        acp_config._acp_agents = {"reviewer": acp_config.ACPAgentConfig(model="acp-m", command="x", description="x")}
        try:
            assert _fields(find_model_references("acp-m", config)) == ["acp.reviewer.model"]
        finally:
            acp_config._acp_agents = previous

    def test_managed_agents(self, monkeypatch) -> None:
        monkeypatch.setattr(mod, "list_custom_agents", lambda: [AgentConfig(name="course-video", model="vg-m"), AgentConfig(name="other", model=None)])
        assert _fields(find_model_references("vg-m", _config())) == ["agent.course-video.model"]

    def test_broken_agents_dir_does_not_break_the_guard(self, monkeypatch) -> None:
        def boom() -> list[AgentConfig]:
            raise RuntimeError("agents dir unreadable")

        monkeypatch.setattr(mod, "list_custom_agents", boom)
        assert find_model_references("vg-m", _config(video_gen={"script_model": "vg-m"})) != []


class TestSeedAgents:
    def test_real_seed_agents_declare_no_model(self) -> None:
        """预置 agent 的 model 当前全为 null；断言数量与形状，防止有人填了名字却没进守卫视野。"""
        models = mod._seed_agent_models()
        assert len(models) >= 6
        assert all(model is None for _, model in models), models
        assert find_model_references("anything", _config()) == []

    def test_seed_agent_model_is_a_reference(self, monkeypatch, tmp_path: Path) -> None:
        (tmp_path / "demo").mkdir()
        (tmp_path / "demo" / "config.yaml").write_text("name: demo\nmodel: seed-m\n", encoding="utf-8")
        (tmp_path / "novel").mkdir()  # 没有 config.yaml 的目录被跳过
        monkeypatch.setattr(mod, "SEED_DIR", tmp_path)
        assert mod._seed_agent_models() == [("demo", "seed-m")]
        assert _fields(find_model_references("seed-m", _config())) == ["seed_agent.demo.model"]

    def test_unreadable_or_malformed_seed_agent_config_is_skipped(self, monkeypatch, tmp_path: Path) -> None:
        """读不出来（权限 / 编码）或不是对象的 seed agent 配置只跳过那一个：停用守卫不能因为一个坏文件整体 500。"""
        (tmp_path / "binary").mkdir()
        (tmp_path / "binary" / "config.yaml").write_bytes(b"\xff\xfe\x00model: x")
        (tmp_path / "list").mkdir()
        (tmp_path / "list" / "config.yaml").write_text("- a\n- b\n", encoding="utf-8")
        (tmp_path / "ok").mkdir()
        (tmp_path / "ok" / "config.yaml").write_text("model: seed-ok\n", encoding="utf-8")
        monkeypatch.setattr(mod, "SEED_DIR", tmp_path)
        assert mod._seed_agent_models() == [("ok", "seed-ok")]


class TestGuardInputs:
    def test_empty_name_or_missing_config(self) -> None:
        config = _config(summarization={"model_name": "s"})  # 空名不会匹配任何引用
        assert find_model_references("", config) == []
        assert find_model_references("m", None) == []

    def test_reference_shape(self) -> None:
        (ref,) = find_model_references("m", _config(summarization={"model_name": "m"}))
        assert ref.as_dict() == {"field": "summarization.model_name", "model": "m", "source": "config.yaml summarization 段"}


class TestDescribe:
    def test_lists_fields_and_truncates(self) -> None:
        assert describe_references([]) == ""
        one = [mod.ModelReference("mode_defaults.flash", "m", "x")]
        assert "mode_defaults.flash" in describe_references(one)
        many = [mod.ModelReference(f"f{i}", "m", "x") for i in range(10)]
        text = describe_references(many)
        assert "f7" in text and "f8" not in text and "等 10 处" in text


@pytest.mark.slow
def test_gateway_imports_in_a_bare_interpreter() -> None:
    """生产导入路径没有测试 conftest 的 ``deerflow.subagents`` 桩。

    refs 若在模块导入期直接 import ``deerflow.subagents``，裸解释器里 ``import app.gateway.app``
    会因环状导入失败、网关起不来——而定向测试全绿（桩把它盖住了）。这条用例在子进程里走真实路径。
    """
    backend_root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(backend_root)}
    probe = "import app.gateway.app;import app.gateway.model_config.refs as refs;refs.find_model_references('no-such-model', None);print('bare-import-ok')"
    result = subprocess.run([sys.executable, "-c", probe], cwd=backend_root, env=env, capture_output=True, text=True, timeout=180)
    assert result.returncode == 0, result.stderr[-2000:]
    assert "bare-import-ok" in result.stdout
