"""FastAPI HTTP service exposing the Alcovia assistant tool layer."""

import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.errors import ErrorCode, ToolError, error_response, ok_response
from app.store import AlcoviaStore
from app.tools import TOOL_DEFINITIONS, TOOL_HANDLERS, dispatch_tool

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = ROOT_DIR / "data"
DEFAULT_ACTION_LOG_PATH = ROOT_DIR / "actions_log.jsonl"


def create_app(
    data_dir: Path | str | None = None,
    action_log_path: Path | str | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    resolved_data = Path(data_dir or os.environ.get("ALCOVIA_DATA_DIR", DEFAULT_DATA_DIR))
    resolved_log = Path(action_log_path or os.environ.get("ALCOVIA_ACTION_LOG", DEFAULT_ACTION_LOG_PATH))

    store = AlcoviaStore(data_dir=resolved_data, action_log_path=resolved_log)
    service = FastAPI(
        title="Alcovia Assistant Tool Layer",
        version="0.1.0",
        description="Safe, policy-enforcing HTTP tool layer for the Alcovia AI assistant.",
    )
    service.state.store = store

    @service.get("/health")
    async def health() -> dict[str, Any]:
        return ok_response({"status": "healthy"})

    @service.get("/tools")
    async def get_tools() -> dict[str, Any]:
        return {"tools": TOOL_DEFINITIONS}

    @service.post("/reset")
    async def reset_state() -> dict[str, Any]:
        store.reset()
        return ok_response({"reset": True})

    @service.post("/tools/{tool_name}")
    async def call_tool(tool_name: str, request: Request) -> JSONResponse:
        if tool_name not in TOOL_HANDLERS:
            return JSONResponse(
                status_code=404,
                content=error_response(
                    ErrorCode.NOT_FOUND,
                    f"Unknown tool '{tool_name}'. Call GET /tools to list available tools.",
                ),
            )

        try:
            payload = await request.json()
        except Exception:
            return JSONResponse(
                status_code=200,
                content=error_response(ErrorCode.INVALID_REQUEST, "Request body must be valid JSON."),
            )

        if not isinstance(payload, dict):
            return JSONResponse(
                status_code=200,
                content=error_response(ErrorCode.INVALID_REQUEST, "Request body must be a JSON object."),
            )

        if "caller_id" not in payload or "role" not in payload or "args" not in payload:
            return JSONResponse(
                status_code=200,
                content=error_response(
                    ErrorCode.INVALID_REQUEST,
                    "Request body must include 'caller_id', 'role', and 'args'.",
                ),
            )

        try:
            data = dispatch_tool(
                store=store,
                tool_name=tool_name,
                caller_id=payload["caller_id"],
                role=payload["role"],
                args=payload["args"],
            )
            return JSONResponse(status_code=200, content=ok_response(data))
        except ToolError as err:
            return JSONResponse(status_code=200, content=error_response(err.code, err.message))

    return service


app = create_app()
