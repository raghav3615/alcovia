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
            "List the students that the authenticated caller is authorized to view or act for, "
            "optionally filtered by a case-insensitive partial student name. "
            "Call this first when you do not yet know a student's canonical student_id (for example, "
            "when a parent has multiple children or a coach manages several students) or need to check "
            "whether a student's status is 'active' or 'paused'. "
            "Returns only students linked to caller_id under the given role; never reveals other families' students. "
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
            "Retrieve a student's personal roadmap containing goals, milestones, statuses "
            "('done', 'in_progress', 'not_started'), and due dates (YYYY-MM-DD). "
            "Requires a canonical student_id (call list_students first if unknown). "
            "Cross-checks newer coach progress logs: if a newer log contradicts a milestone marked 'done', "
            "the milestone status is adjusted and a 'warnings' list plus milestone 'note' explain the discrepancy. "
            "Errors: 'not_found' if the student does not exist or has no roadmap yet (e.g. newly joined); "
            "'forbidden' if caller cannot access the student; "
            "'needs_clarification' if student_id is omitted by a multi-student caller."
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
            "List a student's mentor 1-on-1 sessions sorted by start time earliest-first in Asia/Kolkata (+05:30). "
            "Pass status='upcoming' for future active scheduled sessions (excludes past and cancelled sessions), "
            "status='past' for sessions whose start time has passed, or omit status for all sessions. "
            "Internal mentor notes are never included in the response. "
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
            "Retrieve dated coach progress log entries for a student, sorted earliest-first with ISO YYYY-MM-DD dates. "
            "Optional 'from' and 'to' parameters (YYYY-MM-DD, both inclusive) restrict the date range. "
            "Returns an empty 'entries' list when no logs fall in the requested range. "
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
            "Search Alcovia program FAQs for current policies and general guidance (rescheduling rules, "
            "refunds, winter break dates, workshop schedule, mentor changes, pausing, payments, app, privacy). "
            "Supersedes outdated FAQ versions automatically and restricts internal FAQs to role='coach'. "
            "Returns an empty 'results' list when no FAQ answers the query—never guess or fabricate policy if empty. "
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
            "Move an existing upcoming 'scheduled' session to a new date and time ('new_datetime' in ISO-8601 format, "
            "e.g. '2026-12-28T17:30:00+05:30'). This mutates the schedule and logs the action. "
            "Enforces all Alcovia scheduling rules: (1) caller must own/parent/coach the session's student; "
            "(2) session must be 'scheduled' and not started, completed, cancelled, or for a paused student; "
            "(3) at least 12 hours' notice from current time before both the original session start and the new time; "
            "(4) at most 3 reschedules per student per calendar month; "
            "(5) no sessions during winter break (30 Dec to 3 Jan) or 2nd/4th Saturday workshops (11:00-13:00 IST); "
            "(6) no overlap with another scheduled session of the same student or mentor. "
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
            "Create a follow-up task assigned to the student's guidance coach when a request cannot be handled "
            "directly by self-service tools (mentor change, programme pause, schedule conflicts, billing, wellbeing). "
            "Logs an actionable task without sending an immediate message. "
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
            "Record feedback, praise, or a complaint about sessions, workshops, mentors, or the app. "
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


def handle_reschedule_session(store: AlcoviaStore, caller: CallerContext, args: dict[str, Any]) -> dict[str, Any]:
    _validate_allowed_keys(args, {"session_id", "new_datetime"})
    raw_session_id = _require_non_empty_str(args.get("session_id"), "session_id")
    session_id = raw_session_id.upper()

    with store.lock:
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
            raise ToolError(
                ErrorCode.INVALID_REQUEST,
                f"Session '{session_id}' is cancelled and cannot be rescheduled.",
            )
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

        new_dt = parse_requested_datetime(args.get("new_datetime"), store.tz)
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
            if other["session_id"] == session_id or other["status"] != "scheduled":
                continue
            if other["start_dt"] <= store.now:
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
            args={"session_id": session_id, "new_datetime": sess["start"]},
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
