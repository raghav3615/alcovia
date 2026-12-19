"""Centralized caller authentication and student authorization checks."""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from app.errors import ErrorCode, ToolError

if TYPE_CHECKING:
    from app.store import AlcoviaStore

VALID_ROLES = frozenset({"teen", "parent", "coach"})


@dataclass(frozen=True)
class CallerContext:
    caller_id: str
    role: str
    accessible_student_ids: frozenset[str]


def authenticate_caller(store: "AlcoviaStore", caller_id: Any, role: Any) -> CallerContext:
    """Validate caller identity and role, and compute authorized student scope."""
    if not isinstance(role, str) or not role.strip():
        raise ToolError(
            ErrorCode.INVALID_REQUEST, "Missing or invalid 'role'; expected 'teen', 'parent', or 'coach'."
        )
    norm_role = role.strip().lower()
    if norm_role not in VALID_ROLES:
        raise ToolError(
            ErrorCode.INVALID_REQUEST,
            f"Invalid role {role!r}; must be one of 'teen', 'parent', or 'coach'.",
        )

    if not isinstance(caller_id, str) or not caller_id.strip():
        raise ToolError(ErrorCode.INVALID_REQUEST, "Missing or invalid 'caller_id'.")
    norm_caller_id = caller_id.strip().upper()

    if norm_role == "teen":
        if norm_caller_id not in store.students:
            raise ToolError(ErrorCode.FORBIDDEN, f"Unknown teen caller '{norm_caller_id}'.")
        return CallerContext(
            caller_id=norm_caller_id,
            role=norm_role,
            accessible_student_ids=frozenset({norm_caller_id}),
        )

    if norm_role == "parent":
        parent = store.parents.get(norm_caller_id)
        if parent is None:
            raise ToolError(ErrorCode.FORBIDDEN, f"Unknown parent caller '{norm_caller_id}'.")
        # Enforce bidirectional parent <-> student linkage
        linked = frozenset(
            sid
            for sid in parent["student_ids"]
            if sid in store.students and norm_caller_id in store.students[sid]["parent_ids"]
        )
        return CallerContext(caller_id=norm_caller_id, role=norm_role, accessible_student_ids=linked)

    coach = store.coaches.get(norm_caller_id)
    if coach is None:
        raise ToolError(ErrorCode.FORBIDDEN, f"Unknown coach caller '{norm_caller_id}'.")
    # Enforce bidirectional coach <-> student linkage
    assigned = frozenset(
        sid
        for sid in coach["student_ids"]
        if sid in store.students and store.students[sid]["coach_id"] == norm_caller_id
    )
    return CallerContext(caller_id=norm_caller_id, role=norm_role, accessible_student_ids=assigned)


def authorize_student(store: "AlcoviaStore", caller: CallerContext, raw_student_id: Any) -> str:
    """Resolve and verify caller authorization for a target student_id."""
    if raw_student_id is None or (isinstance(raw_student_id, str) and not raw_student_id.strip()):
        if len(caller.accessible_student_ids) > 1:
            raise ToolError(
                ErrorCode.NEEDS_CLARIFICATION,
                "Multiple students are linked to your account. "
                "Please specify 'student_id' (use list_students to look it up).",
            )
        raise ToolError(ErrorCode.INVALID_REQUEST, "Missing required argument: 'student_id'.")

    if not isinstance(raw_student_id, str):
        raise ToolError(ErrorCode.INVALID_REQUEST, "'student_id' must be a string.")

    sid = raw_student_id.strip().upper()
    if sid not in store.students:
        # Check whether the caller passed an ambiguous student name among their own accessible students
        query_name = " ".join(raw_student_id.split()).lower()
        name_matches = [
            s["student_id"]
            for s_id in sorted(caller.accessible_student_ids)
            for s in [store.students[s_id]]
            if query_name in s["name"].lower()
        ]
        if len(name_matches) > 1:
            raise ToolError(
                ErrorCode.NEEDS_CLARIFICATION,
                f"Multiple accessible students match {raw_student_id!r}. "
                "Please specify an exact student_id (call list_students).",
            )
        raise ToolError(ErrorCode.NOT_FOUND, f"Student '{raw_student_id.strip()}' was not found.")

    if sid not in caller.accessible_student_ids:
        raise ToolError(
            ErrorCode.FORBIDDEN,
            f"Caller '{caller.caller_id}' ({caller.role}) is not authorized to access student '{sid}'.",
        )

    return sid
