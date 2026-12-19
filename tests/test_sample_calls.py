"""Contract tests covering sample_calls.json, GET /tools, and POST /reset."""

import json

from tests.conftest import DATA_DIR, call_tool, read_action_log


def test_sample_calls_exact_contract(client):
    samples = json.loads((DATA_DIR / "sample_calls.json").read_text(encoding="utf-8"))
    for sample in samples:
        got = call_tool(
            client,
            tool=sample["tool"],
            caller_id=sample["request"]["caller_id"],
            role=sample["request"]["role"],
            args=sample["request"]["args"],
        )
        expected = sample["response"]
        if sample["tool"] == "search_faqs":
            assert got["ok"] is True
            assert len(got["data"]["results"]) >= 1
            assert got["data"]["results"][0] == expected["data"]["results"][0]
        else:
            assert got == expected, f"Contract mismatch for {sample['tool']}"


def test_get_tools_metadata_and_schemas(client):
    resp = client.get("/tools")
    assert resp.status_code == 200
    body = resp.json()
    assert "tools" in body
    tools = body["tools"]
    expected_names = {
        "list_students",
        "get_roadmap",
        "list_sessions",
        "get_progress",
        "search_faqs",
        "reschedule_session",
        "escalate_to_coach",
        "log_feedback",
    }
    assert {t["name"] for t in tools} == expected_names
    for tool in tools:
        assert isinstance(tool["description"], str) and len(tool["description"]) > 40
        schema = tool["input_schema"]
        assert schema["type"] == "object"
        assert "properties" in schema
        assert "required" in schema


def test_reset_restores_dataset_and_clears_action_log(client_and_log):
    client, log_path = client_and_log

    # Perform mutations across all 3 action tools
    res1 = call_tool(
        client,
        "reschedule_session",
        "P014",
        "parent",
        {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"},
    )
    assert res1["ok"] is True
    assert (
        call_tool(
            client,
            "escalate_to_coach",
            "P009",
            "parent",
            {"student_id": "ST009", "reason": "mentor_change", "summary": "Clash with practice."},
        )["ok"]
        is True
    )
    assert (
        call_tool(
            client,
            "log_feedback",
            "ST010",
            "teen",
            {"student_id": "ST010", "text": "Workshop moved too quickly."},
        )["ok"]
        is True
    )

    assert len(read_action_log(log_path)) == 3

    # Verify change is visible before reset
    before_reset = call_tool(
        client, "list_sessions", "P014", "parent", {"student_id": "ST014", "status": "upcoming"}
    )
    s005_before = next(s for s in before_reset["data"]["sessions"] if s["session_id"] == "S005")
    assert s005_before["start"] == "2026-12-28T17:30:00+05:30"

    # Reset and verify restoration
    reset_resp = client.post("/reset")
    assert reset_resp.status_code == 200
    assert reset_resp.json()["ok"] is True
    assert read_action_log(log_path) == []

    after_reset = call_tool(
        client, "list_sessions", "P014", "parent", {"student_id": "ST014", "status": "upcoming"}
    )
    s005_after = next(s for s in after_reset["data"]["sessions"] if s["session_id"] == "S005")
    assert s005_after["start"] == "2026-12-29T16:30:00+05:30"
