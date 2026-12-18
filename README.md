# Alcovia Tool Service

This project implements the eight-tool HTTP service described in `ASSIGNMENT.md` using Python and FastAPI.

## Running the service

Python 3.9 or newer is required.

```powershell
python -m pip install -r requirements.txt
python app.py
```

The service runs at `http://127.0.0.1:8000`. Swagger UI is available at `http://127.0.0.1:8000/docs`, and the tool descriptions can be read at `http://127.0.0.1:8000/tools`.

Run the test suite with:

```powershell
python -m unittest discover -s tests -v
```

## What I built

The service provides:

- `list_students`
- `get_roadmap`
- `list_sessions`
- `get_progress`
- `search_faqs`
- `reschedule_session`
- `escalate_to_coach`
- `log_feedback`

It also provides `GET /tools` and `POST /reset`. Tool calls use the request and response shapes from `data/sample_calls.json`.

## What I found in the data

The source files are usable, but they contain several cases that need explicit handling:

- Some student IDs and names have inconsistent casing or whitespace.
- Progress log dates use both `YYYY-MM-DD` and `DD/MM/YYYY`.
- One progress entry has a lowercase student ID.
- `sessions.json` contains a duplicate `S057` entry.
- Some scheduled sessions are marked completed or have already passed while still using the scheduled state.
- Session records separate `internal_note` from `summary_for_family`.
- Several FAQs duplicate each other with different answers or policies.
- The newest FAQ entries conflict with older entries.
- The programme has a paused student and cancelled sessions.

These are treated as data conditions rather than guessed-away by exposing a nearest result.

## Decisions and rules

- `meta.json.now` is the only source of current time. It is used for upcoming and past session checks and for reschedule validation.
- Student access is checked centrally. Teens may access only themselves, parents may access only their linked students, and coaches may access only assigned students.
- `list_students` first creates the caller's authorised student set, then applies the optional name filter. A valid search with no matching student returns an empty list rather than a privacy error.
- Specific student operations return `forbidden` when the caller does not have access to that student.
- Session responses never include `internal_note`, mentor IDs, or other coach-only information. Family-facing data uses `summary_for_family` and exposes it as `summary`.
- Past/upcoming are request filters, not stored session statuses. A session is upcoming only when it is scheduled and its start is at or after the value in `meta.json`.
- Duplicate session records are deduplicated by `session_id`.
- Progress dates are normalised for filtering; entries remain sorted by date. An invalid or reversed date range returns `invalid_request`.
- The newest rescheduling FAQ (`F017`) is used for the policy: at least 12 hours' notice and a maximum of three reschedules per student per month.
- Rescheduling is not allowed during the 30 December to 3 January winter break.
- Internal FAQs are hidden from teens and parents but remain available to coaches.
- Extra or missing tool arguments are rejected with `invalid_request`. Unknown tools and unknown students use `not_found`.
- Reschedule, escalation, and feedback actions append to `actions_log.jsonl`. Reschedules update the in-memory session data and are visible to later calls.
- `POST /reset` restores all JSON data and clears `actions_log.jsonl`.
