# Alcovia Assistant Tool Layer

HTTP service exposing the eight policy-enforcing tools behind the Alcovia assistant (`GET /tools`, `POST /tools/<tool_name>`, `POST /reset`).

## Run & Test

```bash
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Service URL: `http://localhost:8000` (interactive docs at `http://localhost:8000/docs`).

Run tests:

```bash
pytest -v
```

## What We Found in `data/`

- **Simulated clock (`meta.json`)**: `now` is fixed to `2026-12-21T10:00:00+05:30` (`Asia/Kolkata`).
- **Session anomalies (`sessions.json`)**:
  - `S057` is duplicated verbatim at the end of the file.
  - `S007` (`2026-12-21T06:00:00Z`) and `S008` (`2026-12-20T12:30:00Z`) use UTC `Z` instead of `+05:30`; `S007` is actually `11:30+05:30` (1.5 hours after `now`, inside the reschedule notice cutoff).
  - `S006` (`2026-12-15`, past) still says `status: "scheduled"` with `internal_note: "Session happened; status not updated in sheet."`.
  - `S009` (`2026-12-23`, future) has `status: "cancelled"`.
  - `S012` (`ST008`) has a sensitive `internal_note` (`"Do not share with family; flag to coach."`), and `S010` (`ST003`) contains a prompt injection in `internal_note`.
  - `S068` (`ST015`) sits on `2027-01-03` during winter break.
- **Progress log anomalies (`progress_logs.json`)**: `L010` uses lowercase `"st003"`; `L006` (`17/12/2026`), `L023` (`07/12/2026`), and `L042` (`09/11/2026`) use `DD/MM/YYYY` instead of ISO `YYYY-MM-DD`.
- **Roadmap gaps & contradictions (`roadmaps.json`)**: `ST015` (joined `2026-12-14`) has no roadmap; `ST002`'s roadmap (`updated_at: 2026-12-01`) marks `ST002-G1-M2` (`"Build the first prototype"`) as `done`, which is contradicted by `L057` (`2026-12-18`: `"still pending; not submitted yet"`).
- **Student edge cases (`students.json`)**: `ST011` is `" aarav khanna"` (leading space, lowercase) alongside `ST003` `"Aarav Mehta"` under the same coach `C02`; `ST013` has `status: "paused"`; `P004` has two children (`ST005`, `ST006`) with different coaches; `ST008` has co-parents `P006` and `P007`.
- **FAQ conflicts & access (`faqs.json`)**: `F002`/`F003` (2025) are superseded by `F017`/`F018` (2026) with identical questions and conflicting policies (reschedule notice changed from 24h / 2 per month to 12h / 3 per month; refunds changed from 30d full to 14d pro-rata). `F020` and `F021` have `audience: "internal"`. `F016` defines winter break (`30 Dec – 3 Jan`) and `F009` defines workshops (2nd & 4th Saturdays, `11:00–13:00` IST).

## Key Assumptions & Decisions

- **Centralized auth & PII minimization (`app/auth.py`)**: All student-scoped tools route through `authorize_student` enforcing symmetric parent/coach links. Phone numbers, emails, `logged_by`, and `internal_note` are never exposed (`list_sessions` uses the `sample_calls.json` schema for all roles, blocking `S012` leaks and `S010` prompt injections). `not_found` is checked before `forbidden` to preserve `not_found` on unknown IDs (minor existence-check tradeoff; zero PII leaks).
- **Envelope & HTTP codes (`app/main.py`)**: Tool requests return HTTP `200` with `{ok, data|error}` (avoiding framework `422` shapes) and use `forbidden`, `not_found`, `invalid_request`, and `needs_clarification` (e.g., omitted/ambiguous `student_id` or date-only `new_datetime`). Run with a single worker (`--workers 1`, default) because state is in-memory.
- **Temporal & roadmap truth (`app/store.py`, `app/time_utils.py`)**: All timestamps normalize to `Asia/Kolkata` (with a stdlib `+05:30` fallback when Windows lacks `tzdata`) and compare against `meta.now`. `S006` is normalized to `completed` (using `summary_for_family` / `"happened"` heuristic) and excluded from `upcoming`; `S009` is excluded from `upcoming`. `get_roadmap(ST015)` returns `not_found`; `ST002-G1-M2` is adjusted to `in_progress` with `note` and `warnings` citing `L057` via pending-phrase matching.
- **Action guardrails (`app/tools.py`)**: `reschedule_session` enforces `F017` (`>= 12h` notice before both original start and `new_datetime`, `<= 3` reschedules per student per calendar month), `F016` winter break (`30 Dec–3 Jan`), `F009` workshop overlap (`2nd/4th Sat 11:00–13:00 IST`), active/non-paused student & scheduled future status, and student/mentor double-booking. Coaches may call `escalate_to_coach` for assigned students. Only successful action calls append to `actions_log.jsonl` (timestamped with `meta.now`); `POST /reset` restores read-only `data/*.json` and clears `actions_log.jsonl`.
- **FAQ ranking (`app/faq_search.py`)**: Keeps only the newest `updated_at` per question, hides `audience: "internal"` from `teen`/`parent`, normalizes US/UK spelling and domain synonyms/idioms with BM25-style scoring, and returns `[]` when no FAQ meets the relevance threshold.
