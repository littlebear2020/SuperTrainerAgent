"""model-config 包的错误类型：带 HTTP 状态码与机器可读 code，router 统一转成 HTTPException。"""

from __future__ import annotations

from typing import Any


class ModelConfigError(Exception):
    """模型配置写入口的业务拒绝。``status`` 是 HTTP 状态码，``details`` 进响应 detail。"""

    def __init__(self, status: int, code: str, message: str, *, details: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details

    def to_detail(self) -> dict[str, Any]:
        detail: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details is not None:
            detail["details"] = self.details
        return detail


class InvalidInput(ModelConfigError):
    """422：请求本身不合法（参数、组合、密钥字段）。"""

    def __init__(self, code: str, message: str, *, details: Any = None) -> None:
        super().__init__(422, code, message, details=details)


class Conflict(ModelConfigError):
    """409：与当前库状态冲突（乐观锁版本不符、唯一键占用、需要确认）。"""

    def __init__(self, code: str, message: str, *, details: Any = None) -> None:
        super().__init__(409, code, message, details=details)


class Missing(ModelConfigError):
    """404：对象不存在。"""

    def __init__(self, code: str, message: str, *, details: Any = None) -> None:
        super().__init__(404, code, message, details=details)


__all__ = ["Conflict", "InvalidInput", "Missing", "ModelConfigError"]
