"""HTTP 层可识别的业务错误。"""

from __future__ import annotations

from typing import Any, Optional


class ApiError(Exception):
    def __init__(self, status_code: int, code: str, message: str,
                 extra: Optional[dict[str, Any]] = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.extra = extra or {}

    def to_detail(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, **self.extra}


class InputError(ApiError):
    def __init__(self, code: str, message: str, extra: Optional[dict[str, Any]] = None):
        super().__init__(422, code, message, extra)


class ConflictError(ApiError):
    """扫图/擦拭与既有全部扫图矛盾，整笔退回且不写入。"""

    def __init__(self, message: str, conflicts: list[dict],
                 preserved_review: Optional[dict] = None):
        extra = {"conflicts": conflicts}
        if preserved_review is not None:
            extra["preserved_review"] = preserved_review
        super().__init__(409, "SCAN_CONTRADICTION", message, extra)
