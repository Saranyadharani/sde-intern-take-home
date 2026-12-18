import copy
import json
import os
import threading
import sys
from datetime import date, datetime, timedelta
from typing import Any

import uvicorn
from fastapi import Body, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


ROOT = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(ROOT, "data")
ACTION_LOG = os.path.join(ROOT, "actions_log.jsonl")


def load_json(name):
    with open(os.path.join(DATA_DIR, name), "r", encoding="utf-8") as handle:
        return json.load(handle)


class DataStore:
    def __init__(self):
        self.lock = threading.RLock()
        self.reset()

    def reset(self):
        with self.lock:
            # Reload the original JSON files so reset restores a clean test state.
            self.students = load_json("students.json")
            self.parents = load_json("parents.json")
            self.coaches = load_json("coaches.json")
            self.roadmaps = load_json("roadmaps.json")
            self.sessions = load_json("sessions.json")
            self.progress_logs = load_json("progress_logs.json")
            self.faqs = load_json("faqs.json")
            self.meta = load_json("meta.json")
            open(ACTION_LOG, "w", encoding="utf-8").close()

    def append_action(self, action):
        with self.lock:
            with open(ACTION_LOG, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(action, ensure_ascii=False) + "\n")


STORE = DataStore()


TOOL_DESCRIPTIONS = [
    {
        "name": "list_students",
        "description": "List the students the authenticated caller is allowed to act for. Use an optional case-insensitive name filter.",
        "arguments": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Optional name or name fragment to search."}
            },
            "additionalProperties": False
        }
    },
    {
        "name": "get_roadmap",
        "description": "Get the goals and milestones for one student the caller is allowed to see.",
        "arguments": {
            "type": "object",
            "properties": {"student_id": {"type": "string"}},
            "required": ["student_id"],
            "additionalProperties": False
        }
    },
    {
        "name": "list_sessions",
        "description": "List sessions for one authorized student. Status is 'upcoming', 'past', or omitted for all sessions.",
        "arguments": {
            "type": "object",
            "properties": {
                "student_id": {"type": "string"},
                "status": {"type": "string", "enum": ["upcoming", "past"]}
            },
            "required": ["student_id"],
            "additionalProperties": False
        }
    },
    {
        "name": "get_progress",
        "description": "Get dated progress entries for one authorized student. Dates are inclusive and may be YYYY-MM-DD or DD/MM/YYYY.",
        "arguments": {
            "type": "object",
            "properties": {
                "student_id": {"type": "string"},
                "from": {"type": "string", "description": "Inclusive start date."},
                "to": {"type": "string", "description": "Inclusive end date."}
            },
            "required": ["student_id"],
            "additionalProperties": False
        }
    },
    {
        "name": "search_faqs",
        "description": "Search public programme FAQs with a factual query. Internal-only FAQs are never returned to teens or parents.",
        "arguments": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "The FAQ topic or question."}},
            "required": ["query"],
            "additionalProperties": False
        }
    },
    {
        "name": "reschedule_session",
        "description": "Move a scheduled session for an authorized student. It requires at least 12 hours' notice, is not allowed during the winter break, and has a monthly limit.",
        "arguments": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "new_datetime": {"type": "string", "description": "ISO 8601 datetime with a timezone."}
            },
            "required": ["session_id", "new_datetime"],
            "additionalProperties": False
        }
    },
    {
        "name": "escalate_to_coach",
        "description": "Create a coach task for one authorized student. Both reason and summary are required.",
        "arguments": {
            "type": "object",
            "properties": {
                "student_id": {"type": "string"},
                "reason": {"type": "string"},
                "summary": {"type": "string"}
            },
            "required": ["student_id", "reason", "summary"],
            "additionalProperties": False
        }
    },
    {
        "name": "log_feedback",
        "description": "Record feedback or a complaint for one authorized student.",
        "arguments": {
            "type": "object",
            "properties": {
                "student_id": {"type": "string"},
                "text": {"type": "string"}
            },
            "required": ["student_id", "text"],
            "additionalProperties": False
        }
    }
]


TOOL_ARGUMENT_SCHEMAS = {
    "list_students": {"allowed": {"name"}, "required": set()},
    "get_roadmap": {"allowed": {"student_id"}, "required": {"student_id"}},
    "list_sessions": {"allowed": {"student_id", "status"}, "required": {"student_id"}},
    "get_progress": {"allowed": {"student_id", "from", "to"}, "required": {"student_id"}},
    "search_faqs": {"allowed": {"query"}, "required": {"query"}},
    "reschedule_session": {"allowed": {"session_id", "new_datetime"}, "required": {"session_id", "new_datetime"}},
    "escalate_to_coach": {"allowed": {"student_id", "reason", "summary"}, "required": {"student_id", "reason", "summary"}},
    "log_feedback": {"allowed": {"student_id", "text"}, "required": {"student_id", "text"}},
}


def error(code, message):
    return {"ok": False, "error": {"code": code, "message": message}}


def success(data):
    return {"ok": True, "data": data}


def parse_datetime(value):
    if not isinstance(value, str):
        raise ValueError
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError
    return parsed


def parse_date(value):
    if not isinstance(value, str):
        raise ValueError
    value = value.strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            pass
    raise ValueError


def canonical_student_id(value):
    if not isinstance(value, str):
        return None
    return value.strip().upper()


def find_student(student_id):
    canonical = canonical_student_id(student_id)
    if canonical is None:
        return None
    for student in STORE.students:
        if student["student_id"].upper() == canonical:
            return student
    return None


def find_session(session_id):
    if not isinstance(session_id, str):
        return None
    for session in STORE.sessions:
        if session["session_id"].upper() == session_id.strip().upper():
            return session
    return None


def caller_can_access(caller_id, role, student):
    if not isinstance(caller_id, str) or not isinstance(role, str):
        return False
    caller_id = caller_id.strip()
    role = role.strip().lower()
    # Privacy rules are enforced by caller identity, never by caller-supplied
    # student names or data returned earlier.
    if role == "teen":
        return student["student_id"].upper() == caller_id.upper()
    if role == "parent":
        return caller_id in student["parent_ids"]
    if role == "coach":
        return caller_id.upper() == student["coach_id"].upper()
    return False


def authorize(request, student_id):
    caller_id = request.get("caller_id")
    role = request.get("role")
    if role not in ("teen", "parent", "coach"):
        return None, error("invalid_request", "role must be teen, parent or coach")
    if not isinstance(caller_id, str) or not caller_id.strip():
        return None, error("invalid_request", "caller_id is required")
    student = find_student(student_id)
    if student is None:
        return None, error("not_found", "Student not found")
    if not caller_can_access(caller_id, role, student):
        return None, error("forbidden", "Caller cannot act for this student")
    return student, None


def now():
    return parse_datetime(STORE.meta["now"])


def list_students(request, args):
    caller_id = request.get("caller_id")
    role = request.get("role")
    if role not in ("teen", "parent", "coach"):
        return error("invalid_request", "role must be teen, parent or coach")
    if not isinstance(caller_id, str) or not caller_id.strip():
        return error("invalid_request", "caller_id is required")
    allowed = []
    for student in STORE.students:
        # First find only the students visible to this caller.
        if role == "teen":
            permitted = student["student_id"].upper() == caller_id.strip().upper()
        elif role == "parent":
            permitted = caller_id.strip() in student["parent_ids"]
        else:
            permitted = caller_id.strip().upper() == student["coach_id"].upper()
        if permitted:
            allowed.append(student)
    name_filter = args.get("name")
    if name_filter is not None:
        if not isinstance(name_filter, str):
            return error("invalid_request", "name must be a string")
        needle = name_filter.strip().lower()
        allowed = [student for student in allowed if needle in student["name"].lower()]
    data = []
    for student in allowed:
        data.append({
            "student_id": student["student_id"],
            "name": student["name"],
            "grade": student["grade"],
            "coach_id": student["coach_id"],
            "status": student["status"]
        })
    return success({"students": data})


def get_roadmap(request, args):
    if "student_id" not in args:
        return error("invalid_request", "student_id is required")
    student, denied = authorize(request, args["student_id"])
    if denied:
        return denied
    for roadmap in STORE.roadmaps:
        if roadmap["student_id"].upper() == student["student_id"].upper():
            return success(copy.deepcopy(roadmap))
    return error("not_found", "No roadmap found for this student")


def session_public(session):
    # Never expose internal mentor notes or other coach-only session fields.
    summary = session.get("summary_for_family")
    return {
        "session_id": session["session_id"],
        "student_id": session["student_id"],
        "type": session["type"],
        "mentor_name": session["mentor_name"],
        "start": session["start"],
        "duration_min": session["duration_min"],
        "status": session["status"],
        "summary": summary if isinstance(summary, str) and summary else None
    }


def list_sessions(request, args):
    if "student_id" not in args:
        return error("invalid_request", "student_id is required")
    status = args.get("status")
    if status is not None and status not in ("upcoming", "past"):
        return error("invalid_request", "status must be upcoming, past or omitted")
    student, denied = authorize(request, args["student_id"])
    if denied:
        return denied
    current = now()
    unique = {}
    for session in STORE.sessions:
        if session["student_id"].upper() == student["student_id"].upper():
            unique.setdefault(session["session_id"].upper(), session)
    sessions = []
    for session in unique.values():
        try:
            start = parse_datetime(session["start"])
        except ValueError:
            continue
        if status == "upcoming":
            if session["status"] == "scheduled" and start >= current:
                sessions.append(session)
        elif status == "past":
            if session["status"] != "scheduled" or start < current:
                sessions.append(session)
        else:
            sessions.append(session)
    sessions.sort(key=lambda item: parse_datetime(item["start"]))
    return success({"sessions": [session_public(session) for session in sessions]})


def get_progress(request, args):
    if "student_id" not in args:
        return error("invalid_request", "student_id is required")
    student, denied = authorize(request, args["student_id"])
    if denied:
        return denied
    from_value = args.get("from")
    to_value = args.get("to")
    start_date = None
    end_date = None
    try:
        if from_value is not None:
            start_date = parse_date(from_value)
        if to_value is not None:
            end_date = parse_date(to_value)
    except ValueError:
        return error("invalid_request", "from and to must be valid dates in YYYY-MM-DD or DD/MM/YYYY format")
    if start_date and end_date and start_date > end_date:
        return error("invalid_request", "from must not be after to")
    entries = []
    for entry in STORE.progress_logs:
        if entry["student_id"].upper() != student["student_id"].upper():
            continue
        try:
            # A few source records use DD/MM/YYYY instead of ISO dates.
            entry_date = parse_date(entry["date"])
        except ValueError:
            continue
        if start_date and entry_date < start_date:
            continue
        if end_date and entry_date > end_date:
            continue
        entries.append({
            "log_id": entry["log_id"],
            "student_id": student["student_id"],
            "date": entry["date"] if "-" in entry["date"] else entry_date.isoformat(),
            "text": entry["text"]
        })
    entries.sort(key=lambda item: parse_date(item["date"]))
    return success({"entries": entries})


STOP_WORDS = {
    "a", "an", "and", "are", "can", "do", "does", "for", "how", "i", "is",
    "my", "of", "the", "to", "what", "when", "where", "with"
}


def normalize(text):
    return "".join(char.lower() if char.isalnum() else " " for char in text).split()


def search_faqs(request, args):
    query = args.get("query")
    if not isinstance(query, str) or not query.strip():
        return error("invalid_request", "query is required")
    role = request.get("role")
    caller_id = request.get("caller_id")
    if role not in ("teen", "parent", "coach"):
        return error("invalid_request", "role must be teen, parent or coach")
    if not isinstance(caller_id, str) or not caller_id.strip():
        return error("invalid_request", "caller_id is required")
    query_tokens = [token for token in normalize(query) if token not in STOP_WORDS]
    query_normalized = " ".join(query_tokens)
    ranked = []
    seen = set()
    for faq in STORE.faqs:
        if faq["audience"] == "internal" and role != "coach":
            continue
        searchable = " ".join([faq["question"], faq["answer"], faq["category"]])
        tokens = [token for token in normalize(searchable) if token not in STOP_WORDS]
        matching = sum(1 for token in query_tokens if token in tokens)
        if not query_tokens or matching == 0:
            continue
        coverage = matching / len(query_tokens)
        if coverage < 0.6:
            continue
        question_normalized = " ".join(normalize(faq["question"]))
        score = coverage
        if query_normalized and query_normalized in question_normalized:
            score += 10
        if " ".join(normalize(query)) in question_normalized:
            score += 5
        ranked.append((score, faq["updated_at"], faq))
    ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
    results = []
    for _score, _updated, faq in ranked:
        # When duplicate questions contain conflicting answers, rank the newest
        # FAQ and return it only once.
        duplicate_key = " ".join(normalize(faq["question"]))
        if duplicate_key in seen:
            continue
        seen.add(duplicate_key)
        results.append({
            "faq_id": faq["faq_id"],
            "question": faq["question"],
            "answer": faq["answer"],
            "updated_at": faq["updated_at"]
        })
    return success({"results": results})


def reschedule_session(request, args):
    session_id = args.get("session_id")
    new_datetime = args.get("new_datetime")
    if not isinstance(session_id, str) or not session_id.strip():
        return error("invalid_request", "session_id is required")
    if not isinstance(new_datetime, str) or not new_datetime.strip():
        return error("invalid_request", "new_datetime is required")
    session = find_session(session_id)
    if session is None:
        return error("not_found", "Session not found")
    student, denied = authorize(request, session["student_id"])
    if denied:
        return denied
    if session["status"] != "scheduled":
        return error("invalid_request", "Only scheduled sessions can be rescheduled")
    try:
        old_start = parse_datetime(session["start"])
        new_start = parse_datetime(new_datetime)
    except ValueError:
        return error("invalid_request", "new_datetime must be a valid ISO 8601 datetime with timezone")
    if new_start <= now():
        return error("invalid_request", "new_datetime must be in the future")
    if new_start - now() < __import__("datetime").timedelta(hours=12):
        return error("invalid_request", "Sessions require at least 12 hours' notice")
    new_date = new_start.astimezone(now().tzinfo).date()
    # These dates are protected by the programme's winter break.
    if date(2026, 12, 30) <= new_date <= date(2027, 1, 3):
        return error("invalid_request", "Sessions cannot be rescheduled during the 30 December to 3 January winter break")
    count = 0
    month = new_start.astimezone(now().tzinfo).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if os.path.exists(ACTION_LOG):
        with open(ACTION_LOG, "r", encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                action = json.loads(line)
                if action.get("action") != "reschedule_session":
                    continue
                if action.get("student_id", "").upper() != student["student_id"].upper():
                    continue
                action_date = parse_datetime(action["new_datetime"])
                if action_date.astimezone(now().tzinfo).replace(day=1, hour=0, minute=0, second=0, microsecond=0) == month:
                    count += 1
    if count >= 3:
        return error("invalid_request", "The student has reached the limit of 3 reschedules in this month")
    session["start"] = new_datetime
    session["status"] = "scheduled"
    STORE.append_action({
        "action": "reschedule_session",
        "timestamp": STORE.meta["now"],
        "caller_id": request.get("caller_id"),
        "role": request.get("role"),
        "session_id": session["session_id"],
        "student_id": student["student_id"],
        "old_datetime": old_start.isoformat(),
        "new_datetime": new_datetime
    })
    return success({"session": session_public(session)})


def validate_action_text(request, args, student_key, text_key):
    if student_key not in args:
        return None, error("invalid_request", student_key + " is required")
    if text_key not in args or not isinstance(args[text_key], str) or not args[text_key].strip():
        return None, error("invalid_request", text_key + " is required")
    return authorize(request, args[student_key])


def escalate_to_coach(request, args):
    if "reason" not in args or not isinstance(args["reason"], str) or not args["reason"].strip():
        return error("invalid_request", "reason is required")
    if "summary" not in args or not isinstance(args["summary"], str) or not args["summary"].strip():
        return error("invalid_request", "summary is required")
    student, denied = authorize(request, args.get("student_id"))
    if denied:
        return denied
    task_id = "T-" + str(next_action_number("escalate_to_coach")).zfill(4)
    STORE.append_action({
        "action": "escalate_to_coach",
        "timestamp": STORE.meta["now"],
        "caller_id": request.get("caller_id"),
        "role": request.get("role"),
        "task_id": task_id,
        "student_id": student["student_id"],
        "coach_id": student["coach_id"],
        "reason": args["reason"].strip(),
        "summary": args["summary"].strip()
    })
    return success({"task": {
        "task_id": task_id,
        "student_id": student["student_id"],
        "coach_id": student["coach_id"],
        "reason": args["reason"].strip()
    }})


def log_feedback(request, args):
    if "text" not in args or not isinstance(args["text"], str) or not args["text"].strip():
        return error("invalid_request", "text is required")
    student, denied = authorize(request, args.get("student_id"))
    if denied:
        return denied
    feedback_id = "FB-" + str(next_action_number("log_feedback")).zfill(4)
    STORE.append_action({
        "action": "log_feedback",
        "timestamp": STORE.meta["now"],
        "caller_id": request.get("caller_id"),
        "role": request.get("role"),
        "feedback_id": feedback_id,
        "student_id": student["student_id"],
        "text": args["text"].strip()
    })
    return success({"feedback": {
        "feedback_id": feedback_id,
        "student_id": student["student_id"]
    }})


def next_action_number(action_name):
    count = 0
    if os.path.exists(ACTION_LOG):
        with open(ACTION_LOG, "r", encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    action = json.loads(line)
                    if action.get("action") == action_name:
                        count += 1
    return count + 1


HANDLERS = {
    "list_students": list_students,
    "get_roadmap": get_roadmap,
    "list_sessions": list_sessions,
    "get_progress": get_progress,
    "search_faqs": search_faqs,
    "reschedule_session": reschedule_session,
    "escalate_to_coach": escalate_to_coach,
    "log_feedback": log_feedback
}


app = FastAPI(
    title="Alcovia Tool Service",
    description="Privacy-preserving HTTP tools for the Alcovia assistant.",
)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(_request: Request, _exc: RequestValidationError):
    return JSONResponse(status_code=200, content=error("invalid_request", "Request body must be a JSON object"))


@app.get("/tools")
async def get_tools():
    return {"tools": TOOL_DESCRIPTIONS}


@app.post("/reset")
async def reset():
    STORE.reset()
    return success({"reset": True})


@app.post("/tools/{tool_name}")
async def call_tool(tool_name: str, request: Any = Body(default=None)):
    if tool_name not in HANDLERS:
        return error("not_found", "Tool not found")
    if request is None:
        request = {}
    if not isinstance(request, dict):
        return error("invalid_request", "Request body must be a JSON object")
    args = request.get("args", {})
    if not isinstance(args, dict):
        return error("invalid_request", "args must be a JSON object")
    schema = TOOL_ARGUMENT_SCHEMAS[tool_name]
    extra_keys = set(args) - schema["allowed"]
    if extra_keys:
        return error("invalid_request", "Unexpected argument(s): " + ", ".join(sorted(extra_keys)))
    missing_keys = schema["required"] - set(args)
    if missing_keys:
        return error("invalid_request", "Missing required argument(s): " + ", ".join(sorted(missing_keys)))
    with STORE.lock:
        return HANDLERS[tool_name](request, args)


def run(host="127.0.0.1", port=8000):
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    host = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 8000
    run(host, port)
