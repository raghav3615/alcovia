"""Tool metadata definitions (GET /tools) and policy-enforcing tool handlers."""

from datetime import timedelta
from typing import Any, Callable

from app.auth import CallerContext, authenticate_caller, authorize_student
from app.errors import ErrorCode, ToolError
from app.faq_search import search_faq_entries
from app.store import AlcoviaStore
from app.time_utils import (
    format_ist,
    is_in_winter_break,
    overlaps_workshop,
    parse_query_date,
    parse_requested_datetime,
)

RESCHEDULE_MIN_NOTICE = timedelta(hours=12)
MAX_RESCHEDULES_PER_MONTH = 3

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "list_students",
        "description": (
            "List students the caller is authorized to view or act for (returns student_id, name, grade, coach_id, "
            "status), optionally filtered by case-insensitive partial name. "
            "Call this first when student_id is unknown (e.g. multi-child parent or coach) or to check if a student "
            "is 'active' or 'paused'. Never reveals other families' students. "
            "Errors: 'invalid_request' for malformed input; 'forbidden' if caller_id/role is unrecognized."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Optional case-insensitive partial or full student name filter (e.g. 'Aarav').",
                }
            },
            "required": [],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_roadmap",
        "description": (
            "Retrieve a student's personal roadmap (student_id, updated_at, goals with milestones, status "
            "'done'|'in_progress'|'not_started', and due_date YYYY-MM-DD). "
            "Requires a canonical student_id (call list_students first if unknown). "
            "Cross-checks newer coach progress logs: if a newer log contradicts a milestone marked 'done', "
            "its status is adjusted to 'in_progress' with a milestone 'note' and top-level 'warnings' list. "
            "Errors: 'not_found' if the student does not exist or has no roadmap yet (e.g. newly joined); "
            "'forbidden' if caller cannot access the student; "
            "'needs_clarification' if student_id is omitted by a multi-student caller or matches multiple names."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Canonical student identifier (e.g. 'ST001').",
                }
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_sessions",
        "description": (
            "List a student's mentor 1-on-1 sessions (session_id, student_id, type, mentor_name, start, "
            "duration_min, status, summary) sorted earliest-first in Asia/Kolkata (+05:30). "
            "Relative to simulated now ('2026-12-21T10:00:00+05:30'), pass status='upcoming' for future active "
            "scheduled sessions (excludes past and cancelled), status='past' for sessions already started, "
            "or omit status for all sessions including cancelled ones. Internal mentor notes are never returned. "
            "Errors: 'forbidden' if caller cannot access student_id; 'not_found' if student_id does not exist; "
            "'invalid_request' if status is not 'upcoming' or 'past'; "
            "'needs_clarification' if student_id is omitted by a multi-student caller."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Canonical student identifier (e.g. 'ST001').",
                },
                "status": {
                    "type": "string",
                    "enum": ["upcoming", "past"],
                    "description": (
                        "Optional filter: 'upcoming' (future active scheduled sessions), "
                        "'past' (already occurred), or omit for all sessions."
                    ),
                },
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_progress",
        "description": (
            "Retrieve dated coach progress log entries (log_id, student_id, date, text) sorted earliest-first "
            "with ISO YYYY-MM-DD dates. Optional 'from' and 'to' (YYYY-MM-DD, both inclusive) filter the range. "
            "Returns {'entries': []} when no logs fall in the requested range. "
            "Errors: 'forbidden' if caller cannot access student_id; 'not_found' if student_id does not exist; "
            "'invalid_request' if dates are malformed or 'from' is after 'to'; "
            "'needs_clarification' if student_id is omitted by a multi-student caller."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Canonical student identifier (e.g. 'ST012').",
                },
                "from": {
                    "type": "string",
                    "format": "date",
                    "description": "Optional inclusive start date in YYYY-MM-DD format (e.g. '2026-11-01').",
                },
                "to": {
                    "type": "string",
                    "format": "date",
                    "description": "Optional inclusive end date in YYYY-MM-DD format (e.g. '2026-12-21').",
                },
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "search_faqs",
        "description": (
            "Search Alcovia program FAQs for current policies and guidance (rescheduling, refunds, winter break, "
            "workshops, mentor changes, pausing, payments, app, privacy). Returns up to 5 ranked results "
            "(faq_id, question, answer, updated_at), normalizing US/UK spelling and common synonyms. "
            "Supersedes outdated FAQ versions automatically and restricts internal FAQs to role='coach'. "
            "Returns {'results': []} when no FAQ answers the query—never guess or fabricate policy if empty. "
            "Errors: 'invalid_request' if query is empty or non-string; 'forbidden' if caller_id/role is unrecognized."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": (
                        "Natural-language question or keywords to search "
                        "(e.g. 'how long is a mentor session')."
                    ),
                }
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "reschedule_session",
        "description": (
            "Move an existing upcoming 'scheduled' session to new_datetime (ISO-8601, "
            "e.g. '2026-12-28T17:30:00+05:30') and return the updated session object. "
            "Mutates the schedule and appends to actions_log.jsonl. "
            "Evaluated against simulated now ('2026-12-21T10:00:00+05:30', Asia/Kolkata): "
            "(1) caller must own/parent/coach the student; "
            "(2) session must be 'scheduled' and not started, completed, cancelled, or for a paused student; "
            "(3) at least 12 hours' notice before both the original session start and new_datetime; "
            "(4) at most 3 reschedules per student per calendar month; "
            "(5) no sessions during winter break (30 Dec to 3 Jan) or 2nd/4th Saturday workshops (11:00-13:00 IST); "
            "(6) no overlap with another scheduled session of the same student or mentor. "
            "When policy refuses a move (e.g. <12h notice, quota hit, paused student), call escalate_to_coach instead. "
            "Errors: 'forbidden' for unauthorized caller; 'not_found' for unknown session_id; "
            "'needs_clarification' if new_datetime lacks a specific time or is ambiguous prose; "
            "'invalid_request' for policy refusals or invalid inputs."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "session_id": {
                    "type": "string",
                    "description": "Identifier of the scheduled session to move (e.g. 'S005').",
                },
                "new_datetime": {
                    "type": "string",
                    "format": "date-time",
                    "description": (
                        "Exact target start time in ISO-8601 format with timezone preferred "
                        "(e.g. '2026-12-28T17:30:00+05:30'). Naive datetimes default to Asia/Kolkata (+05:30)."
                    ),
                },
            },
            "required": ["session_id", "new_datetime"],
            "additionalProperties": False,
        },
    },
    {
        "name": "escalate_to_coach",
        "description": (
            "Create a follow-up task auto-assigned to the student's existing guidance coach (returns task with "
            "task_id, student_id, coach_id, reason) when self-service tools cannot resolve the request "
            "(mentor change, programme pause, schedule conflicts, billing, wellbeing, or blocked reschedules). "
            "Appends to actions_log.jsonl without sending an immediate message. "
            "Errors: 'forbidden' if caller cannot act for student_id; 'not_found' if student_id does not exist; "
            "'invalid_request' if reason or summary is empty; "
            "'needs_clarification' if student_id is omitted by a multi-student caller."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Canonical student identifier (e.g. 'ST009').",
                },
                "reason": {
                    "type": "string",
                    "description": (
                        "Short category or reason label (e.g. 'mentor_change', 'pause_programme', "
                        "'schedule_conflict', 'billing', 'wellbeing', 'other')."
                    ),
                },
                "summary": {
                    "type": "string",
                    "description": (
                        "Clear, concise summary of what the caller asked for and relevant context for the coach."
                    ),
                },
            },
            "required": ["student_id", "reason", "summary"],
            "additionalProperties": False,
        },
    },
    {
        "name": "log_feedback",
        "description": (
            "Record feedback, praise, or a complaint about sessions, workshops, mentors, or the app "
            "(returns feedback with feedback_id, student_id) and appends it to actions_log.jsonl. "
            "Use when a teen, parent, or coach shares qualitative feedback for the operations team. "
            "Errors: 'forbidden' if caller cannot act for student_id; 'not_found' if student_id does not exist; "
            "'invalid_request' if text is empty; "
            "'needs_clarification' if student_id is omitted by a multi-student caller."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Canonical student identifier (e.g. 'ST010').",
                },
                "text": {
                    "type": "string",
                    "description": "Non-empty feedback or complaint text.",
                },
            },
            "required": ["student_id", "text"],
            "additionalProperties": False,
        },
    },
]


def _validate_allowed_keys(args: dict[str, Any], allowed: set[str]) -> None:
    extra = set(args.keys()) - allowed
    if extra:
        raise ToolError(
            ErrorCode.INVALID_REQUEST,
            f"Unexpected argument(s): {', '.join(sorted(extra))}.",
        )


def _require_non_empty_str(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ToolError(
            ErrorCode.INVALID_REQUEST,
            f"'{field_name}' must be a non-empty string.",
        )
    return value.strip()


def handle_list_students(store: AlcoviaStore, caller: CallerContext, args: dict[str, Any]) -> dict[str, Any]:
    _validate_allowed_keys(args, {"name"})
    raw_name = args.get("name")
    name_filter: str | None = None
    if raw_name is not None:
        if not isinstance(raw_name, str):
            raise ToolError(ErrorCode.INVALID_REQUEST, "'name' must be a string.")
        cleaned = " ".join(raw_name.split()).lower()
        if cleaned:
            name_filter = cleaned

    students_out: list[dict[str, Any]] = []
    for sid in sorted(caller.accessible_student_ids):
        s = store.students[sid]
        if name_filter is not None and name_filter not in s["name"].lower():
            continue
        students_out.append(
            {
                "student_id": s["student_id"],
                "name": s["name"],
                "grade": s["grade"],
                "coach_id": s["coach_id"],
                "status": s["status"],
            }
        )
    return {"students": students_out}


def handle_get_roadmap(store: AlcoviaStore, caller: CallerContext, args: dict[str, Any]) -> dict[str, Any]:
    _validate_allowed_keys(args, {"student_id"})
    sid = authorize_student(store, caller, args.get("student_id"))
    roadmap = store.get_roadmap_copy(sid)
    if roadmap is None:
        student = store.students[sid]
        raise ToolError(
            ErrorCode.NOT_FOUND,
            f"No roadmap exists yet for student '{sid}' (joined on {student['joined_on']}).",
        )
    return roadmap


def handle_list_sessions(store: AlcoviaStore, caller: CallerContext, args: dict[str, Any]) -> dict[str, Any]:
    _validate_allowed_keys(args, {"student_id", "status"})
    sid = authorize_student(store, caller, args.get("student_id"))

    raw_status = args.get("status")
    status_filter: str | None = None
    if raw_status is not None:
        if not isinstance(raw_status, str) or raw_status.strip().lower() not in ("upcoming", "past"):
            raise ToolError(
                ErrorCode.INVALID_REQUEST,
                "'status' must be 'upcoming', 'past', or omitted.",
            )
        status_filter = raw_status.strip().lower()

    with store.lock:
        student_sessions = [s for s in store.sessions.values() if s["student_id"] == sid]
        if status_filter == "upcoming":
            filtered = [s for s in student_sessions if s["start_dt"] > store.now and s["status"] == "scheduled"]
        elif status_filter == "past":
            filtered = [s for s in student_sessions if s["start_dt"] <= store.now]
        else:
            filtered = student_sessions

        filtered.sort(key=lambda s: (s["start_dt"], s["session_id"]))
        return {"sessions": [store.public_session(s) for s in filtered]}


def handle_get_progress(store: AlcoviaStore, caller: CallerContext, args: dict[str, Any]) -> dict[str, Any]:
    _validate_allowed_keys(args, {"student_id", "from", "to"})
    sid = authorize_student(store, caller, args.get("student_id"))

    raw_from = args.get("from")
    raw_to = args.get("to")
    from_date = parse_query_date(raw_from, "from") if raw_from is not None else None
    to_date = parse_query_date(raw_to, "to") if raw_to is not None else None
    if from_date is not None and to_date is not None and from_date > to_date:
        raise ToolError(
            ErrorCode.INVALID_REQUEST,
            f"'from' date ({from_date.isoformat()}) cannot be after 'to' date ({to_date.isoformat()}).",
        )

    entries_out: list[dict[str, Any]] = []
    for entry in store.progress_logs.get(sid, []):
        d = entry["_date_obj"]
        if from_date is not None and d < from_date:
            continue
        if to_date is not None and d > to_date:
            continue
        entries_out.append(
            {
                "log_id": entry["log_id"],
                "student_id": entry["student_id"],
                "date": entry["date"],
                "text": entry["text"],
            }
        )
    return {"entries": entries_out}


def handle_search_faqs(store: AlcoviaStore, caller: CallerContext, args: dict[str, Any]) -> dict[str, Any]:
    _validate_allowed_keys(args, {"query"})
    query = _require_non_empty_str(args.get("query"), "query")
    results = search_faq_entries(store.faqs, query=query, role=caller.role)
    return {"results": results}


def _validate_reschedule(
    store: AlcoviaStore,
    caller: CallerContext,
    raw_session_id: str,
    raw_new_datetime: Any,
) -> tuple[dict[str, Any], str, Any, tuple[str, int, int], int]:
    """Validate authorization, session lifecycle, notice, blackout, quota, and overlaps."""
    session_id = raw_session_id.upper()
    sess = store.sessions.get(session_id)
    if sess is None:
        raise ToolError(ErrorCode.NOT_FOUND, f"Session '{raw_session_id}' was not found.")

    sid = authorize_student(store, caller, sess["student_id"])
    student = store.students[sid]
    if student["status"] == "paused":
        raise ToolError(
            ErrorCode.INVALID_REQUEST,
            f"Cannot reschedule session '{session_id}' while student '{sid}' has status 'paused'.",
        )
    if sess["status"] == "cancelled":
        raise ToolError(ErrorCode.INVALID_REQUEST, f"Session '{session_id}' is cancelled and cannot be rescheduled.")
    if sess["status"] != "scheduled" or sess["start_dt"] <= store.now:
        raise ToolError(
            ErrorCode.INVALID_REQUEST,
            f"Session '{session_id}' has already started or completed and cannot be rescheduled.",
        )
    if sess["start_dt"] - store.now < RESCHEDULE_MIN_NOTICE:
        hours_left = (sess["start_dt"] - store.now).total_seconds() / 3600
        raise ToolError(
            ErrorCode.INVALID_REQUEST,
            f"Sessions require at least 12 hours' notice to reschedule; "
            f"'{session_id}' starts in {hours_left:.1f} hours.",
        )

    new_dt = parse_requested_datetime(raw_new_datetime, store.tz)
    if new_dt <= store.now or (new_dt - store.now) < RESCHEDULE_MIN_NOTICE:
        raise ToolError(
            ErrorCode.INVALID_REQUEST,
            "New session time must be at least 12 hours after the current time "
            f"({format_ist(store.now, store.tz)}).",
        )
    if new_dt == sess["start_dt"]:
        raise ToolError(
            ErrorCode.INVALID_REQUEST,
            f"Session '{session_id}' is already scheduled at {sess['start']}.",
        )

    duration = sess["duration_min"]
    if is_in_winter_break(new_dt, store.tz, duration_min=duration):
        raise ToolError(
            ErrorCode.INVALID_REQUEST,
            "Sessions cannot be scheduled during winter break (30 December to 3 January inclusive).",
        )
    if overlaps_workshop(new_dt, duration, store.tz):
        raise ToolError(
            ErrorCode.INVALID_REQUEST,
            "Requested time overlaps a program workshop (2nd and 4th Saturdays, 11:00 to 13:00 IST).",
        )

    month_key = (sid, store.now.year, store.now.month)
    used_reschedules = store.reschedule_counts.get(month_key, 0)
    if used_reschedules >= MAX_RESCHEDULES_PER_MONTH:
        raise ToolError(
            ErrorCode.INVALID_REQUEST,
            f"Student '{sid}' has already reached the monthly limit of {MAX_RESCHEDULES_PER_MONTH} reschedules.",
        )

    new_end = new_dt + timedelta(minutes=duration)
    for other in store.sessions.values():
        if other["session_id"] == session_id or other["status"] != "scheduled" or other["start_dt"] <= store.now:
            continue
        other_start = other["start_dt"]
        other_end = other_start + timedelta(minutes=other["duration_min"])
        if new_dt < other_end and new_end > other_start:
            if other["student_id"] == sid:
                raise ToolError(
                    ErrorCode.INVALID_REQUEST,
                    f"Requested time conflicts with student '{sid}'s existing session "
                    f"'{other['session_id']}' at {other['start']}.",
                )
            if other["mentor_id"] == sess["mentor_id"]:
                raise ToolError(
                    ErrorCode.INVALID_REQUEST,
                    f"Requested time conflicts with mentor {sess['mentor_name']}'s existing session "
                    f"'{other['session_id']}' at {other['start']}.",
                )
    return sess, sid, new_dt, month_key, used_reschedules


def handle_reschedule_session(store: AlcoviaStore, caller: CallerContext, args: dict[str, Any]) -> dict[str, Any]:
    _validate_allowed_keys(args, {"session_id", "new_datetime"})
    raw_session_id = _require_non_empty_str(args.get("session_id"), "session_id")

    with store.lock:
        sess, sid, new_dt, month_key, used_reschedules = _validate_reschedule(
            store, caller, raw_session_id, args.get("new_datetime")
        )
        previous_start = sess["start"]
        sess["start_dt"] = new_dt
        sess["start"] = format_ist(new_dt, store.tz)
        store.reschedule_counts[month_key] = used_reschedules + 1
        public_sess = store.public_session(sess)

        store.append_action_log(
            action="reschedule_session",
            caller_id=caller.caller_id,
            role=caller.role,
            student_id=sid,
            args={"session_id": sess["session_id"], "new_datetime": sess["start"]},
            result={"session": public_sess, "previous_start": previous_start},
        )
        return {"session": public_sess}


def handle_escalate_to_coach(store: AlcoviaStore, caller: CallerContext, args: dict[str, Any]) -> dict[str, Any]:
    _validate_allowed_keys(args, {"student_id", "reason", "summary"})
    sid = authorize_student(store, caller, args.get("student_id"))
    reason = _require_non_empty_str(args.get("reason"), "reason")
    summary = _require_non_empty_str(args.get("summary"), "summary")

    student = store.students[sid]
    coach_id = student["coach_id"]
    if coach_id not in store.coaches:
        raise ToolError(ErrorCode.NOT_FOUND, f"Assigned coach '{coach_id}' for student '{sid}' was not found.")

    with store.lock:
        task_id = store.next_task_id()
        task = {
            "task_id": task_id,
            "student_id": sid,
            "coach_id": coach_id,
            "reason": reason,
        }
        store.append_action_log(
            action="escalate_to_coach",
            caller_id=caller.caller_id,
            role=caller.role,
            student_id=sid,
            args={"student_id": sid, "reason": reason, "summary": summary},
            result={"task": task},
        )
        return {"task": task}


def handle_log_feedback(store: AlcoviaStore, caller: CallerContext, args: dict[str, Any]) -> dict[str, Any]:
    _validate_allowed_keys(args, {"student_id", "text"})
    sid = authorize_student(store, caller, args.get("student_id"))
    text = _require_non_empty_str(args.get("text"), "text")

    with store.lock:
        feedback_id = store.next_feedback_id()
        feedback = {
            "feedback_id": feedback_id,
            "student_id": sid,
        }
        store.append_action_log(
            action="log_feedback",
            caller_id=caller.caller_id,
            role=caller.role,
            student_id=sid,
            args={"student_id": sid, "text": text},
            result={"feedback": feedback},
        )
        return {"feedback": feedback}


TOOL_HANDLERS: dict[str, Callable[[AlcoviaStore, CallerContext, dict[str, Any]], dict[str, Any]]] = {
    "list_students": handle_list_students,
    "get_roadmap": handle_get_roadmap,
    "list_sessions": handle_list_sessions,
    "get_progress": handle_get_progress,
    "search_faqs": handle_search_faqs,
    "reschedule_session": handle_reschedule_session,
    "escalate_to_coach": handle_escalate_to_coach,
    "log_feedback": handle_log_feedback,
}


def dispatch_tool(
    store: AlcoviaStore,
    tool_name: str,
    caller_id: Any,
    role: Any,
    args: Any,
) -> dict[str, Any]:
    """Authenticate caller and execute the requested tool handler."""
    handler = TOOL_HANDLERS.get(tool_name)
    if handler is None:
        raise ToolError(ErrorCode.NOT_FOUND, f"Unknown tool '{tool_name}'.")

    if not isinstance(args, dict):
        raise ToolError(ErrorCode.INVALID_REQUEST, "'args' must be a JSON object.")

    caller = authenticate_caller(store, caller_id=caller_id, role=role)
    return handler(store, caller, args)
