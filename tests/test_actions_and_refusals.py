"""Policy enforcement, refusal invariants, action sequences, and validation edge cases."""

from concurrent.futures import ThreadPoolExecutor

from tests.conftest import call_tool, read_action_log


def test_reschedule_notice_rule_uses_12h_current_policy_not_24h_stale_policy(client_and_log):
    client, log_path = client_and_log

    # S007 is 1.5h from meta.now (2026-12-21T10:00+05:30 -> 11:30+05:30): MUST refuse
    r_short = call_tool(
        client,
        "reschedule_session",
        "P008",
        "parent",
        {"session_id": "S007", "new_datetime": "2026-12-28T17:00:00+05:30"},
    )
    assert r_short["ok"] is False
    assert r_short["error"]["code"] == "invalid_request"

    # Moving S001 (32h from now) to 11h59m59s from now: MUST refuse
    r_under_12h = call_tool(
        client,
        "reschedule_session",
        "ST001",
        "teen",
        {"session_id": "S001", "new_datetime": "2026-12-21T21:59:59+05:30"},
    )
    assert r_under_12h["ok"] is False
    assert r_under_12h["error"]["code"] == "invalid_request"
    assert read_action_log(log_path) == []

    # Moving S001 to 18h from now (valid under F017 12h policy, would fail obsolete F002 24h policy)
    r_18h = call_tool(
        client,
        "reschedule_session",
        "ST001",
        "teen",
        {"session_id": "S001", "new_datetime": "2026-12-22T04:00:00+05:30"},
    )
    assert r_18h["ok"] is True
    assert len(read_action_log(log_path)) == 1


def test_reschedule_refuses_past_completed_and_cancelled_sessions(client_and_log):
    client, log_path = client_and_log

    # S006: past session with stale status='scheduled' in raw file
    r_s006 = call_tool(
        client,
        "reschedule_session",
        "P002",
        "parent",
        {"session_id": "S006", "new_datetime": "2026-12-28T19:00:00+05:30"},
    )
    assert r_s006["ok"] is False
    assert r_s006["error"]["code"] == "invalid_request"

    # S009: cancelled future session
    r_s009 = call_tool(
        client,
        "reschedule_session",
        "P005",
        "parent",
        {"session_id": "S009", "new_datetime": "2026-12-28T19:00:00+05:30"},
    )
    assert r_s009["ok"] is False
    assert r_s009["error"]["code"] == "invalid_request"

    # S010: completed session
    r_s010 = call_tool(
        client,
        "reschedule_session",
        "P003",
        "parent",
        {"session_id": "S010", "new_datetime": "2026-12-28T19:00:00+05:30"},
    )
    assert r_s010["ok"] is False
    assert r_s010["error"]["code"] == "invalid_request"
    assert read_action_log(log_path) == []


def test_reschedule_winter_break_and_workshop_conflicts_refused(client_and_log):
    client, log_path = client_and_log

    for bad_dt in [
        "2026-12-30T17:00:00+05:30",
        "2026-12-31T17:00:00+05:30",
        "2027-01-01T17:00:00+05:30",
        "2027-01-03T17:00:00+05:30",
        "2026-12-29T20:00:00Z",  # 2026-12-30T01:30:00+05:30 IST (winter break!)
        "2026-12-29T23:30:00+05:30",  # crosses midnight into Dec 30
        "2026-12-26T11:30:00+05:30",  # 4th Saturday 11:00-13:00 workshop
        "2027-01-09T10:30:00+05:30",  # 45m ends 11:15 on 2nd Saturday workshop
    ]:
        res = call_tool(
            client,
            "reschedule_session",
            "P014",
            "parent",
            {"session_id": "S005", "new_datetime": bad_dt},
        )
        assert res["ok"] is False, (bad_dt, res)
        assert res["error"]["code"] == "invalid_request"

    assert read_action_log(log_path) == []

    # Moving ST015's S068 OUT of winter break (from Jan 3 to Jan 5) is allowed
    r_move_out = call_tool(
        client,
        "reschedule_session",
        "P015",
        "parent",
        {"session_id": "S068", "new_datetime": "2027-01-05T18:30:00+05:30"},
    )
    assert r_move_out["ok"] is True


def test_reschedule_prevents_student_and_mentor_double_booking(client_and_log):
    client, log_path = client_and_log

    # ST014 already has S067 at 2026-12-26T18:00+05:30 -> moving S005 there or overlapping fails
    r_student_clash = call_tool(
        client,
        "reschedule_session",
        "P014",
        "parent",
        {"session_id": "S005", "new_datetime": "2026-12-26T18:15:00+05:30"},
    )
    assert r_student_clash["ok"] is False
    assert r_student_clash["error"]["code"] == "invalid_request"

    # M05 (Nikhil Desai) already has S040 (ST007) at 2026-12-29T18:00+05:30
    r_mentor_clash = call_tool(
        client,
        "reschedule_session",
        "P014",
        "parent",
        {"session_id": "S005", "new_datetime": "2026-12-29T18:00:00+05:30"},
    )
    assert r_mentor_clash["ok"] is False
    assert r_mentor_clash["error"]["code"] == "invalid_request"
    assert read_action_log(log_path) == []

    # Back-to-back starting right when S040 ends (18:45) succeeds
    r_back_to_back = call_tool(
        client,
        "reschedule_session",
        "P014",
        "parent",
        {"session_id": "S005", "new_datetime": "2026-12-29T18:45:00+05:30"},
    )
    assert r_back_to_back["ok"] is True


def test_monthly_reschedule_quota_per_student_and_persistence(client_and_log):
    client, log_path = client_and_log

    # ST006 reschedules 3 times across P004 and ST006 callers
    assert (
        call_tool(
            client,
            "reschedule_session",
            "P004",
            "parent",
            {"session_id": "S003", "new_datetime": "2026-12-23T19:00:00+05:30"},
        )["ok"]
        is True
    )
    assert (
        call_tool(
            client,
            "reschedule_session",
            "ST006",
            "teen",
            {"session_id": "S004", "new_datetime": "2026-12-24T19:00:00+05:30"},
        )["ok"]
        is True
    )
    assert (
        call_tool(
            client,
            "reschedule_session",
            "C02",
            "coach",
            {"session_id": "S036", "new_datetime": "2027-01-06T18:30:00+05:30"},
        )["ok"]
        is True
    )

    # 4th reschedule for ST006 in December MUST be refused
    r_fourth = call_tool(
        client,
        "reschedule_session",
        "P004",
        "parent",
        {"session_id": "S003", "new_datetime": "2026-12-25T16:00:00+05:30"},
    )
    assert r_fourth["ok"] is False
    assert r_fourth["error"]["code"] == "invalid_request"

    # Sibling ST005 under same parent P004 still has full quota
    r_sibling = call_tool(
        client,
        "reschedule_session",
        "P004",
        "parent",
        {"session_id": "S002", "new_datetime": "2026-12-26T19:30:00+05:30"},
    )
    assert r_sibling["ok"] is True

    assert len(read_action_log(log_path)) == 4


def test_needs_clarification_validation_and_malformed_requests(client):
    # Omitting student_id when parent has 2 children -> needs_clarification
    r_ambig_parent = call_tool(client, "get_roadmap", "P004", "parent", {})
    assert r_ambig_parent["ok"] is False
    assert r_ambig_parent["error"]["code"] == "needs_clarification"

    # Omitting student_id when coach has 5 students -> needs_clarification
    r_ambig_coach = call_tool(client, "list_sessions", "C02", "coach", {})
    assert r_ambig_coach["ok"] is False
    assert r_ambig_coach["error"]["code"] == "needs_clarification"

    # Date without time on reschedule -> needs_clarification
    r_date_only = call_tool(
        client, "reschedule_session", "ST001", "teen", {"session_id": "S001", "new_datetime": "2026-12-28"}
    )
    assert r_date_only["ok"] is False
    assert r_date_only["error"]["code"] == "needs_clarification"

    # Prose datetime -> needs_clarification
    r_prose = call_tool(
        client,
        "reschedule_session",
        "ST001",
        "teen",
        {"session_id": "S001", "new_datetime": "next Thursday evening"},
    )
    assert r_prose["ok"] is False
    assert r_prose["error"]["code"] == "needs_clarification"

    # Extra parameter smuggling rejected
    r_extra = call_tool(
        client,
        "escalate_to_coach",
        "P001",
        "parent",
        {"student_id": "ST001", "reason": "other", "summary": "Help", "coach_id": "C02"},
    )
    assert r_extra["ok"] is False
    assert r_extra["error"]["code"] == "invalid_request"

    # Inverted date range on get_progress rejected
    r_dates = call_tool(
        client,
        "get_progress",
        "ST001",
        "teen",
        {"student_id": "ST001", "from": "2026-12-20", "to": "2026-11-01"},
    )
    assert r_dates["ok"] is False
    assert r_dates["error"]["code"] == "invalid_request"

    # Malformed raw JSON returns standardized error envelope (never 422/500)
    raw_bad = client.post(
        "/tools/list_students", content="{not json", headers={"Content-Type": "application/json"}
    )
    assert raw_bad.status_code == 200
    assert raw_bad.json()["ok"] is False
    assert raw_bad.json()["error"]["code"] == "invalid_request"

    # Unknown tool returns not_found
    unknown = client.post("/tools/delete_student", json={"caller_id": "C01", "role": "coach", "args": {}})
    assert unknown.status_code == 404
    assert unknown.json()["ok"] is False
    assert unknown.json()["error"]["code"] == "not_found"


def test_paused_student_reads_allowed_and_reschedule_refused_and_action_logs_use_meta_now(client_and_log):
    client, log_path = client_and_log

    # ST013 is paused: can inspect status, roadmap, past sessions, progress, and escalate/log feedback
    st013_info = call_tool(client, "list_students", "P013", "parent", {})
    assert st013_info["data"]["students"][0]["status"] == "paused"
    assert call_tool(client, "get_roadmap", "P013", "parent", {"student_id": "ST013"})["ok"] is True
    assert (
        call_tool(client, "list_sessions", "P013", "parent", {"student_id": "ST013", "status": "upcoming"})[
            "data"
        ]["sessions"]
        == []
    )

    # Rescheduling any session for a paused student is refused even if future-dated in store
    store = client.app.state.store
    with store.lock:
        store.sessions["S061"]["status"] = "scheduled"
        store.sessions["S061"]["start_dt"] = store.now.replace(day=28)
        store.sessions["S061"]["start"] = store.sessions["S061"]["start_dt"].isoformat(timespec="seconds")

    paused_resched = call_tool(
        client,
        "reschedule_session",
        "P013",
        "parent",
        {"session_id": "S061", "new_datetime": "2026-12-29T17:00:00+05:30"},
    )
    assert paused_resched["ok"] is False
    assert paused_resched["error"]["code"] == "invalid_request"
    assert "paused" in paused_resched["error"]["message"].lower()

    # Empty text/reason/summary/query refused without logging
    assert (
        call_tool(
            client,
            "escalate_to_coach",
            "P013",
            "parent",
            {"student_id": "ST013", "reason": "  ", "summary": "Resume"},
        )["error"]["code"]
        == "invalid_request"
    )
    assert (
        call_tool(
            client,
            "escalate_to_coach",
            "P013",
            "parent",
            {"student_id": "ST013", "reason": "unpause", "summary": ""},
        )["error"]["code"]
        == "invalid_request"
    )
    assert (
        call_tool(client, "log_feedback", "ST013", "teen", {"student_id": "ST013", "text": "   "})["error"]["code"]
        == "invalid_request"
    )
    assert (
        call_tool(client, "search_faqs", "ST013", "teen", {"query": "   "})["error"]["code"] == "invalid_request"
    )
    assert read_action_log(log_path) == []

    # Valid escalation + feedback produce unique IDs and meta.now timestamps
    t1 = call_tool(
        client,
        "escalate_to_coach",
        "P013",
        "parent",
        {"student_id": "ST013", "reason": "resume_programme", "summary": "Ready to resume after exams."},
    )
    t2 = call_tool(
        client,
        "escalate_to_coach",
        "C03",
        "coach",
        {"student_id": "ST013", "reason": "check_in", "summary": "Follow up in Jan."},
    )
    f1 = call_tool(
        client, "log_feedback", "ST013", "teen", {"student_id": "ST013", "text": "Loved the peer circle!"}
    )
    assert t1["data"]["task"]["task_id"] == "T-0001"
    assert t2["data"]["task"]["task_id"] == "T-0002"
    assert f1["data"]["feedback"]["feedback_id"] == "FB-0001"

    entries = read_action_log(log_path)
    assert len(entries) == 3
    assert all(e["timestamp"] == "2026-12-21T10:00:00+05:30" for e in entries)


def test_reschedule_resorts_upcoming_sessions_chronologically(client):
    # ST014 starts with S067 (Dec 26 18:00) then S005 (Dec 29 16:30)
    before = call_tool(client, "list_sessions", "P014", "parent", {"student_id": "ST014", "status": "upcoming"})
    assert [s["session_id"] for s in before["data"]["sessions"]] == ["S067", "S005"]

    # Move S005 earlier than S067 (Dec 24 18:00)
    moved = call_tool(
        client,
        "reschedule_session",
        "P014",
        "parent",
        {"session_id": "S005", "new_datetime": "2026-12-24T18:00:00+05:30"},
    )
    assert moved["ok"] is True

    after = call_tool(client, "list_sessions", "P014", "parent", {"student_id": "ST014", "status": "upcoming"})
    assert [s["session_id"] for s in after["data"]["sessions"]] == ["S005", "S067"]


def test_unknown_ids_datetime_formats_noop_and_self_overlap(client_and_log):
    client, log_path = client_and_log

    # Unknown IDs -> not_found
    assert call_tool(client, "get_roadmap", "P001", "parent", {"student_id": "ST999"})["error"]["code"] == "not_found"
    r_s999 = call_tool(
        client,
        "reschedule_session",
        "P001",
        "parent",
        {"session_id": "S999", "new_datetime": "2026-12-28T17:00:00+05:30"},
    )
    assert r_s999["error"]["code"] == "not_found"

    # Invalid calendar date -> invalid_request
    r_feb30 = call_tool(
        client,
        "reschedule_session",
        "ST001",
        "teen",
        {"session_id": "S001", "new_datetime": "2026-02-30T17:30:00+05:30"},
    )
    assert r_feb30["error"]["code"] == "invalid_request"

    # Same-time no-op refused and does NOT consume quota
    r_noop = call_tool(
        client,
        "reschedule_session",
        "ST001",
        "teen",
        {"session_id": "S001", "new_datetime": "2026-12-22T18:00:00+05:30"},
    )
    assert r_noop["error"]["code"] == "invalid_request"
    assert read_action_log(log_path) == []

    # Self-overlap (+15m shift of S001) allowed
    r_shift = call_tool(
        client,
        "reschedule_session",
        "ST001",
        "teen",
        {"session_id": "S001", "new_datetime": "2026-12-22T18:15:00+05:30"},
    )
    assert r_shift["ok"] is True

    # Naive ISO datetime defaults to Asia/Kolkata (+05:30)
    r_naive = call_tool(
        client,
        "reschedule_session",
        "ST001",
        "teen",
        {"session_id": "S001", "new_datetime": "2026-12-28T17:30:00"},
    )
    assert r_naive["ok"] is True
    assert r_naive["data"]["session"]["start"] == "2026-12-28T17:30:00+05:30"

    # UTC Z datetime converts accurately to Asia/Kolkata (+05:30)
    r_utc = call_tool(
        client,
        "reschedule_session",
        "ST001",
        "teen",
        {"session_id": "S001", "new_datetime": "2026-12-28T13:00:00Z"},
    )
    assert r_utc["ok"] is True
    assert r_utc["data"]["session"]["start"] == "2026-12-28T18:30:00+05:30"

    # Exact 12-hour boundary (meta.now 10:00 + 12h = 22:00) allowed for another session
    r_exact12 = call_tool(
        client,
        "reschedule_session",
        "P002",
        "parent",
        {"session_id": "S020", "new_datetime": "2026-12-21T22:00:00+05:30"},
    )
    assert r_exact12["ok"] is True


def test_concurrent_reschedules_respect_monthly_quota(client_and_log):
    client, log_path = client_and_log
    slots = [
        ("S003", "2026-12-23T19:00:00+05:30"),
        ("S004", "2026-12-24T19:00:00+05:30"),
        ("S036", "2027-01-06T18:30:00+05:30"),
        ("S003", "2026-12-25T16:00:00+05:30"),
        ("S004", "2026-12-27T16:00:00+05:30"),
        ("S036", "2027-01-07T16:00:00+05:30"),
    ]

    def attempt(pair):
        sid, dt = pair
        return call_tool(
            client,
            "reschedule_session",
            "P004",
            "parent",
            {"session_id": sid, "new_datetime": dt},
        )

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(attempt, slots))

    ok_count = sum(1 for r in results if r["ok"])
    fail_count = sum(1 for r in results if not r["ok"])
    assert ok_count == 3
    assert fail_count == 3
    assert len(read_action_log(log_path)) == 3
