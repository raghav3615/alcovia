"""In-memory normalized data store, cross-source consistency checks, and action logging."""

from copy import deepcopy
from datetime import datetime, tzinfo
import json
from pathlib import Path
import re
import threading
from typing import Any

from app.time_utils import (
    format_ist,
    parse_data_date,
    parse_iso_datetime,
    parse_now_and_tz,
)

_PENDING_PHRASES = (
    "still pending",
    "not submitted",
    "not yet submitted",
    "incomplete",
    "not done",
    "not completed",
)


def _clean_student_name(raw: str) -> str:
    collapsed = " ".join(raw.split())
    # Fix all-lowercase messy entries like " aarav khanna" without mangling "Kiara D'Souza"
    if collapsed == collapsed.lower():
        return collapsed.title()
    return collapsed


def _quote_variants(title: str) -> tuple[str, str]:
    t = " ".join(title.lower().split())
    return t, f"'{t}'"


class AlcoviaStore:
    """Thread-safe repository owning pristine seed loading, clean state, and actions_log.jsonl."""

    def __init__(self, data_dir: Path, action_log_path: Path) -> None:
        self.data_dir = Path(data_dir)
        self.action_log_path = Path(action_log_path)
        self._lock = threading.RLock()

        self.now: datetime
        self.tz: tzinfo
        self.students: dict[str, dict[str, Any]] = {}
        self.parents: dict[str, dict[str, Any]] = {}
        self.coaches: dict[str, dict[str, Any]] = {}
        self.roadmaps: dict[str, dict[str, Any]] = {}
        self.sessions: dict[str, dict[str, Any]] = {}
        self.progress_logs: dict[str, list[dict[str, Any]]] = {}
        self.faqs: list[dict[str, Any]] = []

        self.reschedule_counts: dict[tuple[str, int, int], int] = {}
        self._task_seq = 0
        self._feedback_seq = 0

        self.reset()

    def _read_json(self, filename: str) -> Any:
        return json.loads((self.data_dir / filename).read_text(encoding="utf-8"))

    def reset(self) -> None:
        """Restore pristine dataset from disk and clear actions_log.jsonl."""
        with self._lock:
            meta = self._read_json("meta.json")
            self.now, self.tz = parse_now_and_tz(meta)

            raw_students = self._read_json("students.json")
            self.students = {}
            for s in raw_students:
                sid = s["student_id"].strip().upper()
                self.students[sid] = {
                    "student_id": sid,
                    "name": _clean_student_name(s["name"]),
                    "grade": s["grade"],
                    "coach_id": s["coach_id"].strip().upper(),
                    "parent_ids": [pid.strip().upper() for pid in s["parent_ids"]],
                    "status": s["status"].strip().lower(),
                    "joined_on": s["joined_on"],
                }

            raw_parents = self._read_json("parents.json")
            self.parents = {}
            for p in raw_parents:
                pid = p["parent_id"].strip().upper()
                self.parents[pid] = {
                    "parent_id": pid,
                    "name": " ".join(p["name"].split()),
                    "student_ids": [sid.strip().upper() for sid in p["student_ids"]],
                }

            raw_coaches = self._read_json("coaches.json")
            self.coaches = {}
            for c in raw_coaches:
                cid = c["coach_id"].strip().upper()
                self.coaches[cid] = {
                    "coach_id": cid,
                    "name": " ".join(c["name"].split()),
                    "student_ids": [sid.strip().upper() for sid in c["student_ids"]],
                }

            # Load & normalize progress logs first so roadmaps can cross-check them
            raw_logs = self._read_json("progress_logs.json")
            self.progress_logs = {}
            for entry in raw_logs:
                sid = entry["student_id"].strip().upper()
                parsed_date = parse_data_date(entry["date"])
                normalized = {
                    "log_id": entry["log_id"].strip().upper(),
                    "student_id": sid,
                    "date": parsed_date.isoformat(),
                    "_date_obj": parsed_date,
                    "text": entry["text"],
                }
                self.progress_logs.setdefault(sid, []).append(normalized)
            for sid in self.progress_logs:
                self.progress_logs[sid].sort(key=lambda x: (x["_date_obj"], x["log_id"]))

            raw_roadmaps = self._read_json("roadmaps.json")
            self.roadmaps = {}
            for rm in raw_roadmaps:
                sid = rm["student_id"].strip().upper()
                self.roadmaps[sid] = self._build_roadmap_with_cross_checks(rm, sid)

            # Deduplicate sessions by session_id and normalize timestamps & stale statuses
            raw_sessions = self._read_json("sessions.json")
            self.sessions = {}
            for sess in raw_sessions:
                sess_id = sess["session_id"].strip().upper()
                if sess_id in self.sessions:
                    continue
                start_dt = parse_iso_datetime(sess["start"], self.tz)
                status = sess["status"].strip().lower()
                raw_summary = sess.get("summary_for_family")
                summary = raw_summary if isinstance(raw_summary, str) and raw_summary.strip() else None
                internal_note = sess.get("internal_note") or ""

                # Fix stale 'scheduled' rows that already happened in the past (e.g. S006)
                if status == "scheduled" and start_dt <= self.now:
                    if summary is not None or "happened" in internal_note.lower():
                        status = "completed"

                self.sessions[sess_id] = {
                    "session_id": sess_id,
                    "student_id": sess["student_id"].strip().upper(),
                    "mentor_id": sess["mentor_id"].strip().upper(),
                    "mentor_name": sess["mentor_name"],
                    "type": sess["type"],
                    "start_dt": start_dt,
                    "start": format_ist(start_dt, self.tz),
                    "duration_min": int(sess["duration_min"]),
                    "status": status,
                    "summary": summary,
                }

            # Deduplicate FAQs by normalized question, keeping the newest updated_at
            raw_faqs = self._read_json("faqs.json")
            latest_by_question: dict[str, dict[str, Any]] = {}
            for faq in raw_faqs:
                q_key = " ".join(faq["question"].strip().lower().split())
                existing = latest_by_question.get(q_key)
                if existing is None or faq["updated_at"] > existing["updated_at"]:
                    latest_by_question[q_key] = {
                        "faq_id": faq["faq_id"].strip().upper(),
                        "question": faq["question"],
                        "answer": faq["answer"],
                        "updated_at": faq["updated_at"],
                        "audience": faq.get("audience", "all").strip().lower(),
                    }
            self.faqs = sorted(latest_by_question.values(), key=lambda x: x["faq_id"])

            self.reschedule_counts = {}
            self._task_seq = 0
            self._feedback_seq = 0

            self.action_log_path.parent.mkdir(parents=True, exist_ok=True)
            self.action_log_path.write_text("", encoding="utf-8")

    def _build_roadmap_with_cross_checks(self, rm: dict[str, Any], sid: str) -> dict[str, Any]:
        """Detect milestone statuses contradicted by newer coach progress logs."""
        updated_at_date = parse_data_date(rm["updated_at"])
        newer_logs = [entry for entry in self.progress_logs.get(sid, []) if entry["_date_obj"] > updated_at_date]

        goals_out: list[dict[str, Any]] = []
        warnings: list[str] = []

        for goal in rm["goals"]:
            milestones_out: list[dict[str, Any]] = []
            for m in goal["milestones"]:
                m_copy = {
                    "milestone_id": m["milestone_id"],
                    "title": m["title"],
                    "status": m["status"],
                    "due_date": m["due_date"],
                }
                if m_copy["status"] == "done" and newer_logs:
                    plain_title, quoted_title = _quote_variants(m_copy["title"])
                    for log in newer_logs:
                        log_lower = " ".join(log["text"].lower().split())
                        mentions_milestone = quoted_title in log_lower or re.search(
                            rf"\b{re.escape(plain_title)}\b", log_lower
                        )
                        is_pending = any(p in log_lower for p in _PENDING_PHRASES)
                        if mentions_milestone and is_pending:
                            m_copy["status"] = "in_progress"
                            note = (
                                f"Roadmap (updated {rm['updated_at']}) listed this milestone as 'done', "
                                f"but newer progress log {log['log_id']} ({log['date']}) reports: {log['text']}"
                            )
                            m_copy["note"] = note
                            warnings.append(
                                f"Milestone {m_copy['milestone_id']} ('{m_copy['title']}') adjusted from 'done' to "
                                f"'in_progress' due to newer progress log {log['log_id']} ({log['date']})."
                            )
                            break
                milestones_out.append(m_copy)
            goals_out.append(
                {
                    "goal_id": goal["goal_id"],
                    "title": goal["title"],
                    "milestones": milestones_out,
                }
            )

        out: dict[str, Any] = {
            "student_id": sid,
            "updated_at": rm["updated_at"],
            "goals": goals_out,
        }
        if warnings:
            out["warnings"] = warnings
        return out

    @property
    def lock(self) -> threading.RLock:
        return self._lock

    def public_session(self, sess: dict[str, Any]) -> dict[str, Any]:
        return {
            "session_id": sess["session_id"],
            "student_id": sess["student_id"],
            "type": sess["type"],
            "mentor_name": sess["mentor_name"],
            "start": sess["start"],
            "duration_min": sess["duration_min"],
            "status": sess["status"],
            "summary": sess["summary"],
        }

    def get_roadmap_copy(self, sid: str) -> dict[str, Any] | None:
        rm = self.roadmaps.get(sid)
        return deepcopy(rm) if rm is not None else None

    def next_task_id(self) -> str:
        with self._lock:
            self._task_seq += 1
            return f"T-{self._task_seq:04d}"

    def next_feedback_id(self) -> str:
        with self._lock:
            self._feedback_seq += 1
            return f"FB-{self._feedback_seq:04d}"

    def append_action_log(
        self,
        action: str,
        caller_id: str,
        role: str,
        student_id: str,
        args: dict[str, Any],
        result: dict[str, Any],
    ) -> None:
        entry = {
            "timestamp": format_ist(self.now, self.tz),
            "action": action,
            "caller_id": caller_id,
            "role": role,
            "student_id": student_id,
            "args": args,
            "result": result,
        }
        with self._lock:
            with self.action_log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
