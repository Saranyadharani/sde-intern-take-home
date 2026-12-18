# Alcovia Tool Service

## Run

With dependencies from `requirements.txt` installed, start the service:

```powershell
python app.py
```

The API is at `http://127.0.0.1:8000`; Swagger UI is at `/docs`.

Run the tests:

```powershell
python -m unittest discover -s tests -v
```

## Data findings and decisions

- `meta.json.now` is authoritative. `S006` is marked scheduled but its start has passed; `S007` uses `Z` and starts at 11:30 IST, less than 12 hours away. Past/upcoming filters use parsed start times, and rescheduling requires the current and new starts to be at least 12 hours away.
- `S009` is cancelled but future-dated: it appears only without a status filter. `S057` is an identical duplicate and is returned once. `S068` falls inside the 30 December–3 January break; new reschedule dates in that range are refused.
- `S010` and `S012` contain private notes. Tool responses expose family-safe summaries only.
- `ST011`'s source name has leading whitespace and lowercase letters; names are trimmed and title-cased (`Aarav Khanna`). The lowercase student ID in `L010` is normalized for matching.
- Progress includes `DD/MM/YYYY` dates; they are interpreted day-first and returned as ISO dates. `L057` conflicts with ST002's roadmap, so the two source records are kept separate rather than silently reconciling them.
- `F002`/`F017` and `F003`/`F018` are duplicate questions with changed answers. Search keeps the newest updated entry before ranking. Internal FAQs are coach-only.
- `ST013` is paused; status is reported, but access still follows the normal role/student relationships. `ST015` is new and has no roadmap, so roadmap requests return `not_found`; progress is an empty list.

## Not handled / assumptions

- A paused status alone does not revoke access or block tools; no such rule is specified in the data or assignment.
- Conflicting roadmap and progress records are not automatically reconciled; callers receive each through its own tool.
