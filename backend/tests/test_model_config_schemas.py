"""能力 / 协议族 / 预设枚举与「能力 × 协议族」参数 schema（model-config 批次 1a）。

对应计划验证清单「前端：表单 schema 驱动」的后端一半，以及「禁止出现 api_key」的写入口守卫。
"""

from __future__ import annotations

import json

import pytest

from app.gateway.model_config import schemas
from app.gateway.model_config import secrets as mod
from app.gateway.model_config.errors import InvalidInput
from app.gateway.model_config.schemas import (
    CAPABILITIES,
    COMBOS,
    PRESETS,
    SKILL_EXPORT_ENV_NAMES,
    SkillExports,
    default_pricing_provider,
    find_combo,
    form_schemas,
    validate_channel_shape,
    validate_params,
)


class TestEnumerations:
    def test_exactly_eight_capabilities(self) -> None:
        assert CAPABILITIES == ("llm", "image", "video", "tts", "asr", "ocr", "search", "fetch")
        assert set(schemas.CAPABILITY_SPECS) == set(CAPABILITIES)

    def test_restart_required_is_exactly_image_and_video(self) -> None:
        assert schemas.RESTART_REQUIRED_CAPABILITIES == frozenset({"image", "video"})
        assert schemas.MEDIA_CAPABILITIES == frozenset({"image", "video", "tts", "asr", "ocr", "search", "fetch"})

    def test_only_llm_allows_system_default(self) -> None:
        allowed = {name for name, spec in schemas.CAPABILITY_SPECS.items() if spec.allows_system_default}
        assert allowed == {"llm"}

    def test_provider_slots_match_provider_registry(self) -> None:
        """生图 / 生视频的槽位名与「按名取用」的注册表一一对应（映射现有 provider 类，不新增类）。"""
        from app.gateway.video_gen.providers.registry import ProviderRegistry

        assert schemas.IMAGE_PROVIDER_SLOTS == ProviderRegistry.KNOWN_IMAGE_PROVIDERS
        assert schemas.VIDEO_PROVIDER_SLOTS == ProviderRegistry.KNOWN_VIDEO_PROVIDERS

    def test_each_combo_is_internally_consistent(self) -> None:
        for combo in COMBOS:
            assert combo.capability in CAPABILITIES
            assert combo.protocol_family in schemas.PROTOCOL_FAMILIES
            assert combo.capability in schemas.PROTOCOL_FAMILIES[combo.protocol_family].capabilities
            assert combo.preset is None or combo.preset in PRESETS
            assert combo.restart_required == (combo.capability in schemas.RESTART_REQUIRED_CAPABILITIES)
        keys = [(c.capability, c.protocol_family, c.preset) for c in COMBOS]
        assert len(keys) == len(set(keys)), "同一组合不能登记两次"


class TestFindCombo:
    def test_preset_specific_beats_wildcard(self) -> None:
        assert find_combo("fetch", "reader_fetch", "jina").preset is None
        assert find_combo("tts", "openspeech_tts", "volcengine").preset == "volcengine"
        assert find_combo("tts", "openspeech_tts", "qihu") is None

    def test_llm_accepts_any_preset(self) -> None:
        assert find_combo("llm", "openai_chat", None) is not None
        assert find_combo("llm", "openai_chat", "qihu") is not None
        assert find_combo("llm", "openai_chat", "not-a-preset") is not None


class TestChannelShape:
    def test_known_shapes_pass(self) -> None:
        validate_channel_shape("openai_chat", None)
        validate_channel_shape("openai_chat", "qihu")
        validate_channel_shape("ark_async_task", "ark")
        validate_channel_shape("reader_fetch", None)

    @pytest.mark.parametrize(
        ("family", "preset", "code"),
        [
            ("nope", None, "unknown_protocol_family"),
            ("openai_chat", "nope", "unknown_preset"),
            ("sse_tts", "volcengine", "no_capability_for_channel"),
            ("ark_async_task", "qihu", "no_capability_for_channel"),
            ("ark_async_task", None, "no_capability_for_channel"),
        ],
    )
    def test_bad_shapes_are_422(self, family: str, preset: str | None, code: str) -> None:
        with pytest.raises(InvalidInput) as exc:
            validate_channel_shape(family, preset)
        assert exc.value.status == 422
        assert exc.value.code == code


class TestValidateParams:
    def test_llm_defaults(self) -> None:
        assert validate_params("llm", "openai_chat", None, None) == {}
        assert validate_params("llm", "openai_chat", "qihu", {"max_tokens": 4096}) == {"max_tokens": 4096}

    def test_llm_rejects_secret_fields_at_any_depth(self) -> None:
        value = "sk-SECRETVALUE-9f3a"
        for params, field in (
            ({"api_key": value}, "api_key"),
            ({"extra_body": {"openai_api_key": value}}, "extra_body.openai_api_key"),
            ({"when_thinking_enabled": {"nested": [{"password": value}]}}, "when_thinking_enabled.nested[0].password"),
        ):
            with pytest.raises(InvalidInput) as exc:
                validate_params("llm", "openai_chat", None, params)
            assert exc.value.code == "secret_field_not_allowed"
            assert exc.value.details == {"fields": [field]}, "拒绝详情只报字段路径，不得回显密钥值"

    def test_llm_allows_token_like_provider_params(self) -> None:
        validate_params("llm", "openai_chat", None, {"max_tokens": 100, "top_p": 0.9, "extra_body": {"enable_thinking": True}})

    def test_llm_rejects_column_fields_in_params(self) -> None:
        for reserved in ("name", "model", "api_key"):
            with pytest.raises(InvalidInput) as exc:
                validate_params("llm", "openai_chat", None, {reserved: "x"})
            assert exc.value.code in {"reserved_param", "secret_field_not_allowed"}

    def test_invalid_enum_is_422_without_echoing_input(self) -> None:
        with pytest.raises(InvalidInput) as exc:
            validate_params("llm", "openai_chat", None, {"modes": ["not-a-mode"], "supports_vision": "yes"})
        assert exc.value.code == "invalid_params"
        rendered = json.dumps(exc.value.details, default=str)
        assert "not-a-mode" not in rendered and "yes" not in rendered

    def test_provider_slot_must_be_registered(self) -> None:
        with pytest.raises(InvalidInput) as exc:
            validate_params("video", "qihu_unified", "qihu", {"provider": "kling"})
        assert exc.value.code == "invalid_params"
        assert validate_params("video", "qihu_unified", "qihu", {"provider": "seedance"})["provider"] == "seedance"

    def test_unregistered_combo_is_422(self) -> None:
        """adapter 尚未落地的组合不允许建绑定（360 OCR 本期不接；SSE TTS 只在 360 预设下登记）。"""
        with pytest.raises(InvalidInput) as exc:
            validate_params("ocr", "json_asr", "qihu", {})
        assert exc.value.code == "unknown_combo"
        with pytest.raises(InvalidInput) as exc:
            validate_params("tts", "sse_tts", "volcengine", {"gender": "female"})
        assert exc.value.code == "unknown_combo"


class TestFormSchemas:
    def test_export_is_json_serializable(self) -> None:
        payload = form_schemas()
        json.dumps(payload, ensure_ascii=False)
        assert set(payload) == {"capabilities", "protocol_families", "presets", "combos", "auth_styles", "probe_statuses", "credential_sources", "skill_export_env_names"}

    def test_every_combo_carries_a_json_schema_with_declared_fields(self) -> None:
        combos = form_schemas()["combos"]
        assert len(combos) == len(COMBOS)
        for combo in combos:
            schema = combo["params_schema"]
            assert schema["type"] == "object"
            # 表单字段 = schema 里声明的属性；自由参数的组合（搜索 / 抓取）两者都为空
            assert set(combo["declared_fields"]) == set(schema.get("properties", {}))
            # 「高级参数区禁止出现 api_key」：任何组合的表单都不能把密钥渲染成字段
            assert not [name for name in schema.get("properties", {}) if mod.looks_like_secret_key(name)]

    def test_export_never_offers_a_secret_field(self) -> None:
        text = json.dumps(form_schemas(), ensure_ascii=False)
        assert '"api_key"' not in text and '"secret"' not in text and '"password"' not in text

    def test_every_combo_exports_whether_the_model_is_a_label_and_whether_it_is_metered(self) -> None:
        """向导靠这两个布尔决定「模型」一栏是 id 还是显示名、点「测试」前要不要弹费用确认。"""
        combos = form_schemas()["combos"]
        for exported, combo in zip(combos, COMBOS, strict=True):
            assert exported["model_is_label"] is combo.model_is_label
            assert exported["unmetered"] is combo.unmetered
        assert sum(1 for combo in combos if combo["model_is_label"]) == 9, "360 智搜 / 360 网页分析把 upstream_model 发给上游，不算显示名"
        assert {combo["label"] for combo in combos if combo["unmetered"]} == {"DuckDuckGo 搜索", "Reader 抓取"}

    def test_llm_schema_exposes_mode_enum(self) -> None:
        llm = next(c for c in form_schemas()["combos"] if c["capability"] == "llm")
        assert llm["params_schema"]["properties"]["modes"]["items"]["enum"] == ["flash", "standard", "ultra"]

    def test_family_availability_follows_registered_combos(self) -> None:
        families = {f["name"]: f for f in form_schemas()["protocol_families"]}
        assert families["openai_chat"]["available"] is True
        assert families["openai_chat"]["capabilities"] == ["llm"]
        assert families["openspeech_tts"]["available"] is True
        # 批次 2 登记了 360 的四个协议族
        for family, capability in (("sse_tts", "tts"), ("json_asr", "asr"), ("json_search", "search"), ("chat_browser", "fetch")):
            assert families[family]["available"] is True and families[family]["capabilities"] == [capability], family
        # 批次 3 登记了 DeepSeek 的四个协议族（第五个 stream_tts 是这一批新增的协议族）
        for family, capability in (("multipart_asr", "asr"), ("multipart_ocr", "ocr"), ("json_fetch", "fetch"), ("stream_tts", "tts")):
            assert families[family]["available"] is True and families[family]["capabilities"] == [capability], family
        # 批次 4 登记了豆包的实时识别（能力表里最后一个还没有组合的协议族）
        assert families["ws_asr"]["available"] is True and families["ws_asr"]["capabilities"] == ["asr"]
        assert not [name for name, family in families.items() if not family["available"]], "能力表里声明的协议族现在都登记了组合：没有「选得到却建不了」的协议族"

    def test_family_lists_buildable_presets(self) -> None:
        """协议族 → 可选预设：组合里登记的预设；有「任意预设」组合时再并上声明了适用该协议族的预设
        （渠道的预设只提供默认端点 / 建议 env 名这些提示，不参与该族的能力校验）。"""
        families = {f["name"]: f for f in form_schemas()["protocol_families"]}
        chat = families["openai_chat"]
        assert chat["any_preset"] is True
        assert chat["presets"] == ["ark", "deepseek", "openai_compatible", "qihu"], "种子渠道带的 qihu / ark 预设与 DeepSeek 预设必须能在表单里选到"
        assert families["multipart_ocr"]["any_preset"] is False and families["multipart_ocr"]["presets"] == ["deepseek"]
        assert families["json_search"]["presets"] == ["deepseek", "qihu", "volcengine_search"], "同一个协议族下 360、DeepSeek、豆包各按预设登记"
        assert families["json_fetch"]["presets"] == ["deepseek", "volcengine_search"]
        assert families["ws_asr"]["any_preset"] is False and families["ws_asr"]["presets"] == ["volcengine"], "实时识别挂在 openspeech 那个预设下"
        assert families["openspeech_tts"]["presets"] == ["volcengine"]
        ark = families["ark_async_task"]
        assert ark["any_preset"] is False and ark["presets"] == ["ark"]
        assert families["reader_fetch"]["any_preset"] is True and families["reader_fetch"]["presets"] == ["infoquest", "jina"]

        presets = {preset["name"]: preset for preset in form_schemas()["presets"]}
        assert (presets["volcengine_search"]["families"], presets["volcengine_search"]["suggested_env_var"]) == (["json_search", "json_fetch"], "VOLCENGINE_SEARCH_API_KEY")
        assert presets["volcengine"]["families"] == ["openspeech_tts", "ws_asr"], "渠道表单里同一条火山渠道能选到实时识别"


class TestPricingProvider:
    def test_media_provider_keys(self) -> None:
        assert default_pricing_provider("image", {"provider": "seedream-360"}) == "seedream-360"
        assert default_pricing_provider("video", {"provider": "seedance-fast"}) == "seedance"
        assert default_pricing_provider("video", {"provider": "seedance-ark"}) == "seedance-ark"
        assert default_pricing_provider("tts", {}) == "doubao_tts"
        assert default_pricing_provider("llm", {}) is None
        assert default_pricing_provider("image", None) is None


class TestSkillExports:
    def test_accepts_known_names_and_dedups(self) -> None:
        assert SkillExports.parse({"skill_env_exports": ["QIHU_API_KEY", "QIHU_API_KEY"]}).names == ("QIHU_API_KEY",)
        assert SkillExports.parse(None).names == ()
        assert set(SKILL_EXPORT_ENV_NAMES) == {"QIHU_API_KEY", "VOLCENGINE_VOICE_ACCESS_KEY", "ASR_360_API_KEY"}

    def test_rejects_unknown_and_malformed(self) -> None:
        with pytest.raises(InvalidInput) as exc:
            SkillExports.parse({"skill_env_exports": ["ASR_360_BASE_URL"]})
        assert exc.value.code == "unknown_skill_env_export"
        with pytest.raises(InvalidInput) as exc:
            SkillExports.parse({"skill_env_exports": "QIHU_API_KEY"})
        assert exc.value.code == "invalid_skill_env_exports"
