"""Shared pytest fixtures providing isolated test clients."""

import json
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

from app.main import create_app

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"


@pytest.fixture()
def client_and_log(tmp_path: Path):
    """Create a fresh app instance per test using an isolated temporary action log."""
    log_path = tmp_path / "actions_log.jsonl"
    app = create_app(data_dir=DATA_DIR, action_log_path=log_path)
    with TestClient(app) as client:
        yield client, log_path


@pytest.fixture()
def client(client_and_log):
    c, _ = client_and_log
    return c


def call_tool(client: TestClient, tool: str, caller_id: str, role: str, args: dict) -> dict:
    resp = client.post(
        f"/tools/{tool}",
        json={"caller_id": caller_id, "role": role, "args": args},
    )
    assert resp.status_code == 200
    return resp.json()


def read_action_log(log_path: Path) -> list[dict]:
    if not log_path.exists():
        return []
    lines = [line for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [json.loads(line) for line in lines]
