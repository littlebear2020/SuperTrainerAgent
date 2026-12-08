"""管理员端八能力多渠道模型配置（docs/plans/pending/2026-12-08-model-config-plan.md）。

- ``schemas``：能力 / 协议族 / 预设枚举与「能力 × 协议族」参数 schema；
- ``secrets``：env / encrypted 两种凭据来源与密钥字段守卫；
- ``refs``：模型名引用点枚举（停用守卫）；
- ``store``：三张表的读写、版本戳、乐观锁、seed 与探针记录；
- ``audit``：审计行写入；
- ``routers/admin_model_config.py``：管理端 API。
"""
