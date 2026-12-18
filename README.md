# Alcovia Tool Service

A FastAPI implementation of the eight tools in `ASSIGNMENT.md`.

## Run

Requires Python 3.9+.

```powershell
python -m pip install -r requirements.txt
python app.py
```

- Service: `http://127.0.0.1:8000`
- Swagger UI: `http://127.0.0.1:8000/docs`
- Tool catalogue: `http://127.0.0.1:8000/tools`

Tests:

```powershell
python -m unittest discover -s tests -v
```

## Tools

`list_students`, `get_roadmap`, `list_sessions`, `get_progress`, `search_faqs`, `reschedule_session`, `escalate_to_coach`, and `log_feedback`.

The service also exposes `GET /tools` for the model-readable catalogue and `POST /reset` to restore the source data.

## Data observations

- Student and coach IDs use different casing rules in a few places.
- Progress dates use both `YYYY-MM-DD` and `DD/MM/YYYY`.
- One progress entry uses a lowercase student ID.
- `S057` is duplicated in `sessions.json`.
- Some completed or cancelled sessions remain past their start time or have a scheduled state.
- Sessions separate private mentor notes from family-facing summaries.
- Duplicate FAQs contain older and newer answers.

## Decisions

- `meta.json.now` is the source of current time.
- Access is role-based: teens see themselves, parents see linked students, and coaches see assigned students.
- Unauthorized student access returns `forbidden`; unknown students and tools return `not_found`.
- Missing or extra arguments return `invalid_request`.
- `list_students` filters the caller's authorised set first, so a name with no visible match returns an empty list.
- Private `internal_note` fields are never returned.
- `upcoming` means scheduled and at or after `meta.json.now`; `past` includes completed, cancelled, or already elapsed sessions.
- Progress date ranges are inclusive and support both source date formats.
- Duplicate session IDs are returned once.
- The newest rescheduling FAQ is used: at least 12 hours' notice and at most three reschedules per student per month.
- Rescheduling is blocked during 30 December to 3 January.
- Internal FAQs are visible only to coaches.
- Actions append to `actions_log.jsonl`; rescheduling updates the session visible to later calls.
- Reset restores the original JSON files and clears the action log.
