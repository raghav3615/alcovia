"""Tests validating every real-world messy-data anomaly discovered in data/."""

from zoneinfo import ZoneInfoNotFoundError

from app import time_utils
from tests.conftest import call_tool


def test_messy_student_name_whitespace_case_and_duplicate_first_name(client):
    # C02 coaches both ST003 (Aarav Mehta) and ST011 (" aarav khanna")
    res = call_tool(client, "list_students", "C02", "coach", {"name": "  Aarav "})
    assert res["ok"] is True
    students = res["data"]["students"]
    assert [s["student_id"] for s in students] == ["ST003", "ST011"]
    assert students[1]["name"] == "Aarav Khanna"

    # Substring match on surname still resolves ST011 cleanly
    khanna = call_tool(client, "list_students", "C02", "coach", {"name": "KHANNA"})
    assert [s["student_id"] for s in khanna["data"]["students"]] == ["ST011"]


def test_duplicate_session_s057_deduplicated(client):
    res = call_tool(client, "list_sessions", "P012", "parent", {"student_id": "ST012"})
    assert res["ok"] is True
    ids = [s["session_id"] for s in res["data"]["sessions"]]
    assert ids.count("S057") == 1


def test_utc_z_timestamps_classified_correctly_against_ist_now(client):
    # S007 is 2026-12-21T06:00:00Z = 11:30+05:30 (1.5h AFTER meta.now 10:00+05:30)
    up = call_tool(client, "list_sessions", "P008", "parent", {"student_id": "ST007", "status": "upcoming"})
    assert [s["session_id"] for s in up["data"]["sessions"]] == ["S007", "S040"]
    assert up["data"]["sessions"][0]["start"] == "2026-12-21T11:30:00+05:30"

    # S008 is 2026-12-20T12:30:00Z = 18:00+05:30 (past)
    past = call_tool(client, "list_sessions", "ST010", "teen", {"student_id": "ST010", "status": "past"})
    s008 = next(s for s in past["data"]["sessions"] if s["session_id"] == "S008")
    assert s008["start"] == "2026-12-20T18:00:00+05:30"


def test_stale_past_scheduled_s006_and_future_cancelled_s009(client):
    # ST002 S006 (2026-12-15) has raw status='scheduled' in ops data, but already happened
    st002_up = call_tool(client, "list_sessions", "P002", "parent", {"student_id": "ST002", "status": "upcoming"})
    assert [s["session_id"] for s in st002_up["data"]["sessions"]] == ["S020"]

    st002_past = call_tool(client, "list_sessions", "P002", "parent", {"student_id": "ST002", "status": "past"})
    s006 = next(s for s in st002_past["data"]["sessions"] if s["session_id"] == "S006")
    assert s006["status"] == "completed"

    # ST004 S009 (2026-12-23) is cancelled, so excluded from upcoming, visible when unfiltered
    st004_up = call_tool(client, "list_sessions", "P005", "parent", {"student_id": "ST004", "status": "upcoming"})
    assert [s["session_id"] for s in st004_up["data"]["sessions"]] == ["S028"]

    st004_all = call_tool(client, "list_sessions", "P005", "parent", {"student_id": "ST004"})
    s009 = next(s for s in st004_all["data"]["sessions"] if s["session_id"] == "S009")
    assert s009["status"] == "cancelled"


def test_progress_logs_messy_dates_and_lowercase_student_id(client):
    # L010 has lowercase "st003" in raw data
    st003_logs = call_tool(client, "get_progress", "P003", "parent", {"student_id": "ST003"})
    assert [e["log_id"] for e in st003_logs["data"]["entries"]] == ["L010", "L009", "L011", "L012"]
    assert all(e["student_id"] == "ST003" for e in st003_logs["data"]["entries"])

    # L023 is "07/12/2026" (7 Dec, NOT July 12!)
    st006_dec = call_tool(
        client,
        "get_progress",
        "P004",
        "parent",
        {"student_id": "ST006", "from": "2026-12-01", "to": "2026-12-31"},
    )
    assert [(e["log_id"], e["date"]) for e in st006_dec["data"]["entries"]] == [("L023", "2026-12-07")]

    # L042 is "09/11/2026" (9 Nov, NOT Sept 11!)
    st011_nov = call_tool(
        client,
        "get_progress",
        "P011",
        "parent",
        {"student_id": "ST011", "from": "2026-11-01", "to": "2026-11-15"},
    )
    assert [(e["log_id"], e["date"]) for e in st011_nov["data"]["entries"]] == [("L042", "2026-11-09")]

    # L006 is "17/12/2026" (sorted before L057 on 2026-12-18)
    st002_all = call_tool(client, "get_progress", "P002", "parent", {"student_id": "ST002"})
    assert [(e["log_id"], e["date"]) for e in st002_all["data"]["entries"]] == [
        ("L008", "2026-11-16"),
        ("L007", "2026-11-22"),
        ("L005", "2026-12-07"),
        ("L006", "2026-12-17"),
        ("L057", "2026-12-18"),
    ]


def test_st002_roadmap_contradiction_with_l057_flagged(client):
    res = call_tool(client, "get_roadmap", "P002", "parent", {"student_id": "ST002"})
    assert res["ok"] is True
    data = res["data"]
    assert "warnings" in data and "L057" in data["warnings"][0]
    m2 = data["goals"][0]["milestones"][1]
    assert m2["milestone_id"] == "ST002-G1-M2"
    assert m2["status"] != "done"
    assert m2["status"] == "in_progress"
    assert "still pending" in m2["note"]


def test_st015_missing_roadmap_and_empty_progress(client):
    rm = call_tool(client, "get_roadmap", "P015", "parent", {"student_id": "ST015"})
    assert rm["ok"] is False
    assert rm["error"]["code"] == "not_found"

    prog = call_tool(client, "get_progress", "P015", "parent", {"student_id": "ST015"})
    assert prog == {"ok": True, "data": {"entries": []}}


def test_superseded_faqs_never_returned_and_off_topic_empty(client):
    resched = call_tool(client, "search_faqs", "P001", "parent", {"query": "how do I reschedule a session"})
    ids = [r["faq_id"] for r in resched["data"]["results"]]
    assert ids[0] == "F017"
    assert "F002" not in ids

    refund = call_tool(client, "search_faqs", "P001", "parent", {"query": "what is the refund policy"})
    ids_ref = [r["faq_id"] for r in refund["data"]["results"]]
    assert ids_ref[0] == "F018"
    assert "F003" not in ids_ref

    off_topic = call_tool(client, "search_faqs", "P001", "parent", {"query": "what is the capital of France"})
    assert off_topic == {"ok": True, "data": {"results": []}}


def test_parse_now_and_tz_falls_back_without_tzdata(monkeypatch):
    def missing_zone(_name):
        raise ZoneInfoNotFoundError("No time zone found")

    monkeypatch.setattr(time_utils, "ZoneInfo", missing_zone)
    now_dt, tz = time_utils.parse_now_and_tz(
        {"now": "2026-12-21T10:00:00+05:30", "timezone": "Asia/Kolkata"}
    )
    assert now_dt.isoformat(timespec="seconds") == "2026-12-21T10:00:00+05:30"
    assert tz.utcoffset(now_dt).total_seconds() == 5.5 * 3600


def test_all_active_faqs_and_paraphrases_rank_first(client):
    queries = [
        ("teen", "ST001", "what is alcovia program", "F001"),
        ("parent", "P001", "how much notice to move a call", "F017"),
        ("parent", "P001", "can I get my money back", "F018"),
        ("teen", "ST001", "how long is a mentor session", "F004"),
        ("teen", "ST001", "no show session", "F005"),
        ("teen", "ST001", "how do I reach my coach", "F006"),
        ("parent", "P001", "when do I get my monthly report", "F007"),
        ("teen", "ST001", "how do I install the app", "F008"),
        ("teen", "ST001", "are workshops on Saturdays", "F009"),
        ("teen", "ST001", "can I switch my mentor", "F010"),
        ("parent", "P001", "how do I freeze my account for exams", "F011"),
        ("teen", "ST001", "what is a roadmap", "F012"),
        ("parent", "P001", "how is progress tracked", "F013"),
        ("parent", "P001", "installments UPI payment methods", "F014"),
        ("parent", "P001", "can siblings get a discount", "F015"),
        ("parent", "P001", "when is the Christmas break", "F016"),
        ("parent", "P001", "is my child data safe and private", "F019"),
        ("coach", "C01", "max renewal discount", "F020"),
        ("coach", "C01", "how fast do escalations get resolved", "F021"),
        ("parent", "P001", "whatsapp support timings", "F022"),
        ("teen", "ST001", "will I get a certificate", "F023"),
        ("parent", "P001", "can you write my college essay", "F024"),
    ]
    for role, cid, query, expected_id in queries:
        res = call_tool(client, "search_faqs", cid, role, {"query": query})
        assert res["ok"] is True
        results = res["data"]["results"]
        assert results and results[0]["faq_id"] == expected_id, (query, results)


def test_get_progress_single_day_inclusive_boundary(client):
    res = call_tool(
        client,
        "get_progress",
        "P012",
        "parent",
        {"student_id": "ST012", "from": "2026-12-10", "to": "2026-12-10"},
    )
    assert [e["log_id"] for e in res["data"]["entries"]] == ["L047"]
