"""Error codes, domain exceptions, and standardized envelope responses."""

from enum import Enum
from typing import Any


class ErrorCode(str, Enum):
    FORBIDDEN = "forbidden"
    NOT_FOUND = "not_found"
    INVALID_REQUEST = "invalid_request"
    NEEDS_CLARIFICATION = "needs_clarification"


class ToolError(Exception):
    """Domain-level tool error mapped directly to the JSON error envelope."""

    def __init__(self, code: ErrorCode | str, message: str) -> None:
        self.code = ErrorCode(code)
        self.message = message
        super().__init__(message)


def ok_response(data: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "data": data}


def error_response(code: ErrorCode | str, message: str) -> dict[str, Any]:
    err_code = ErrorCode(code).value
    return {"ok": False, "error": {"code": err_code, "message": message}}
