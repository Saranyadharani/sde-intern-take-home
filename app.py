import json
import logging
import os
import threading
import sys
from datetime import date, datetime, timedelta, timezone
from typing import Any

import uvicorn
from fastapi import Body, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


RESCHEDULE_NOTICE_HOURS = 12
MAX_MONTHLY_RESCHEDULES = 3
WINTER_BREAK_START = date(2026, 12, 30)
WINTER_BREAK_END = date(2027, 1, 3)
SESSION_DURATION_MINUTES = 45
ASIA_KOLKATA_TIMEZONE = timezone(timedelta(hours=5, minutes=30))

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
LOGGER = logging.getLogger(__name__)
FORBIDDEN_MESSAGE = "Caller cannot access this resource"


TOOL_DESCRIPTIONS = [
    {
        "name": "list_students",
        "description": "Use when you need to identify which students the authenticated caller can access. The caller_id and role come from the logged-in app, not from user text. Optionally filter by a case-insensitive name from the user's request. Returns students with student_id, normalized name, grade, coach_id and status; no matching visible name returns an empty list. Errors: forbidden means the caller is unknown for that role or not allowed; invalid_request means arguments or identity fields are invalid.",
        "arguments": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Optional name or name fragment supplied by the user; matching ignores case and surrounding whitespace."}
            },
            "additionalProperties": False
        }
    },
    {
        "name": "get_roadmap",
        "description": "Use when the user asks about one student's goals or milestones. Use caller_id and role from the authenticated app, never from user text. Returns the roadmap's student_id, updated_at, goals, and each goal's milestones (milestone_id, title, status and due_date). Errors: forbidden means the caller is not allowed to access the student or the ID is unknown; invalid_request means arguments are invalid; needs_clarification means ask which authorized student; not_found means no roadmap exists yet.",
        "arguments": {
            "type": "object",
            "properties": {"student_id": {"type": "string", "description": "The target student's ID, selected from list_students."}},
            "required": ["student_id"],
            "additionalProperties": False
        }
    },
    {
        "name": "list_sessions",
        "description": "Use to answer questions about one student's sessions. Use caller_id and role from the authenticated app, never from user text. Returns sessions ordered by start time with session_id, student_id, type, mentor_name, start, duration_min, stored status and family-safe summary; never includes internal notes. 'upcoming' includes scheduled sessions at or after meta.json now; 'past' includes any session whose start is before now; omit status for all sessions. Errors: forbidden means the caller is not allowed or the ID is unknown; invalid_request means arguments or stored dates are invalid; needs_clarification means ask which authorized student.",
        "arguments": {
            "type": "object",
            "properties": {
                "student_id": {"type": "string", "description": "The target student's ID, selected from list_students."},
                "status": {"type": "string", "enum": ["upcoming", "past"], "description": "Optional time filter: upcoming, past, or omit this argument for all sessions."}
            },
            "required": ["student_id"],
            "additionalProperties": False
        }
    },
    {
        "name": "get_progress",
        "description": "Use when the user asks for a student's logged progress. Use caller_id and role from the authenticated app, never from user text. Returns entries with log_id, student_id, ISO date and text, sorted earliest first. A supplied date range is inclusive. Errors: forbidden means the caller is not allowed or the ID is unknown; invalid_request means an argument, date range or stored date is invalid; needs_clarification means ask which authorized student.",
        "arguments": {
            "type": "object",
            "properties": {
                "student_id": {"type": "string", "description": "The target student's ID, selected from list_students."},
                "from": {"type": "string", "description": "Optional inclusive start date supplied by the user, in YYYY-MM-DD or DD/MM/YYYY format."},
                "to": {"type": "string", "description": "Optional inclusive end date supplied by the user, in YYYY-MM-DD or DD/MM/YYYY format."}
            },
            "required": ["student_id"],
            "additionalProperties": False
        }
    },
    {
        "name": "search_faqs",
        "description": "Use for factual questions about the programme. Use caller_id and role from the authenticated app, never from user text. Search with the user's question or topic. Returns matching FAQ IDs, questions, answers and updated dates; only the newest version of duplicate questions is considered. Public FAQs are available to everyone; internal FAQs are available only to coaches. Errors: forbidden means the caller is unknown for the supplied role; invalid_request means the query or identity fields are invalid.",
        "arguments": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "The factual question or topic as asked by the user."}},
            "required": ["query"],
            "additionalProperties": False
        }
    },
    {
        "name": "reschedule_session",
        "description": "ACTION: This changes a session and writes to the action log. Call only after the user has clearly asked to reschedule. Use caller_id and role from the authenticated app, never from user text. Use the session_id returned by list_sessions and a new ISO 8601 datetime with timezone supplied or confirmed by the user. The session must be scheduled, its current start must be in the future and at least 12 hours after meta.json now, and the new time must be at least 12 hours after now and differ from its current start. The new date in Asia/Kolkata cannot be 30 December through 3 January. The 45-minute new slot cannot overlap another scheduled session for the same student or mentor. A student may have at most 3 reschedules in the month of meta.json now. Returns the updated family-safe session. Errors: forbidden means the session ID is unknown or not accessible; invalid_request means bad arguments or a rescheduling rule refused the action.",
        "arguments": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "The session's ID, copied from list_sessions."},
                "new_datetime": {"type": "string", "description": "The user's requested new start time as ISO 8601 with an explicit timezone, for example 2026-12-28T17:30:00+05:30."}
            },
            "required": ["session_id", "new_datetime"],
            "additionalProperties": False
        }
    },
    {
        "name": "escalate_to_coach",
        "description": "ACTION: This creates and logs a coach task. Call only after the user has clearly asked to escalate. Use caller_id and role from the authenticated app, never from user text. Returns the task ID, student ID, assigned coach ID and reason. Errors: forbidden means the caller is not allowed or the student ID is unknown; invalid_request means arguments are invalid; needs_clarification means ask which authorized student.",
        "arguments": {
            "type": "object",
            "properties": {
                "student_id": {"type": "string", "description": "The target student's ID, selected from list_students."},
                "reason": {"type": "string", "description": "A free-text category or reason for the escalation, supplied or confirmed by the user."},
                "summary": {"type": "string", "description": "A concise free-text explanation of the issue and relevant context from the user."}
            },
            "required": ["student_id", "reason", "summary"],
            "additionalProperties": False
        }
    },
    {
        "name": "log_feedback",
        "description": "ACTION: This records feedback in the action log. Call only after the user has clearly asked to submit feedback or a complaint. Use caller_id and role from the authenticated app, never from user text. Returns the feedback ID and student ID; the text itself is not echoed. Errors: forbidden means the caller is not allowed or the student ID is unknown; invalid_request means arguments are invalid; needs_clarification means ask which authorized student.",
        "arguments": {
            "type": "object",
            "properties": {
                "student_id": {"type": "string", "description": "The target student's ID, selected from list_students."},
                "text": {"type": "string", "description": "The feedback or complaint in the user's own words."}
            },
            "required": ["student_id", "text"],
            "additionalProperties": False
        }
    }
]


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


def find_session(session_id):
    if not isinstance(session_id, str):
        return None
    for session in STORE.sessions:
        if session["session_id"].upper() == session_id.strip().upper():
            return session
    return None


def visible_students(caller_id, role):
    if role not in ("teen", "parent", "coach"):
        raise ValueError("role must be teen, parent or coach")
    if not isinstance(caller_id, str) or not caller_id:
        raise ValueError("caller_id is required")

    if role == "teen":
        identity = next((student for student in STORE.students
                         if student["student_id"] == caller_id), None)
        student_ids = [identity["student_id"]] if identity else None
    elif role == "parent":
        identity = next((parent for parent in STORE.parents
                         if parent["parent_id"] == caller_id), None)
        student_ids = identity["student_ids"] if identity else None
    elif role == "coach":
        identity = next((coach for coach in STORE.coaches
                         if coach["coach_id"] == caller_id), None)
        student_ids = identity["student_ids"] if identity else None
    else:
        student_ids = None

    if student_ids is None:
        raise PermissionError
    return [student for student in STORE.students if student["student_id"] in student_ids]


def authorize(request, student_id):
    caller_id = request.get("caller_id")
    role = request.get("role")
    try:
        students = visible_students(caller_id, role)
    except ValueError as exc:
        return None, error("invalid_request", str(exc))
    except PermissionError:
        return None, error("forbidden", FORBIDDEN_MESSAGE)

    if student_id is None:
        if len(students) > 1:
            choices = ", ".join(
                "{} ({})".format(student["name"].strip().title(), student["student_id"])
                for student in students
            )
            return None, error("needs_clarification", "Which student do you mean? Choose from: " + choices)
        return None, error("invalid_request", "student_id is required")
    if not isinstance(student_id, str):
        return None, error("invalid_request", "student_id must be a string")

    student = next(
        (item for item in students if item["student_id"].upper() == student_id.strip().upper()),
        None
    )
    if student is None:
        return None, error("forbidden", FORBIDDEN_MESSAGE)
    return student, None


def now():
    return parse_datetime(STORE.meta["now"])


def list_students(request, args):
    caller_id = request.get("caller_id")
    role = request.get("role")
    try:
        allowed = visible_students(caller_id, role)
    except ValueError as exc:
        return error("invalid_request", str(exc))
    except PermissionError:
        return error("forbidden", FORBIDDEN_MESSAGE)
    name_filter = args.get("name")
    if name_filter is not None:
        needle = name_filter.strip().casefold()
        allowed = [student for student in allowed if needle in student["name"].strip().casefold()]
    data = []
    for student in allowed:
        data.append({
            "student_id": student["student_id"],
            "name": student["name"].strip().title(),
            "grade": student["grade"],
            "coach_id": student["coach_id"],
            "status": student["status"]
        })
    return success({"students": data})


def get_roadmap(request, args):
    student, denied = authorize(request, args.get("student_id"))
    if denied:
        return denied
    for roadmap in STORE.roadmaps:
        if roadmap["student_id"].upper() == student["student_id"].upper():
            return success({
                "student_id": roadmap["student_id"].strip().upper(),
                "updated_at": roadmap["updated_at"],
                "goals": [
                    {
                        "goal_id": goal["goal_id"],
                        "title": goal["title"],
                        "milestones": [
                            {
                                "milestone_id": milestone["milestone_id"],
                                "title": milestone["title"],
                                "status": milestone["status"],
                                "due_date": milestone["due_date"]
                            }
                            for milestone in goal["milestones"]
                        ]
                    }
                    for goal in roadmap["goals"]
                ]
            })
    return error("not_found", "No roadmap has been created yet")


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
    status = args.get("status")
    if status is not None and status not in ("upcoming", "past"):
        return error("invalid_request", "status must be upcoming, past or omitted")
    student, denied = authorize(request, args.get("student_id"))
    if denied:
        return denied
    current = now()
    unique = {}
    parsed_sessions = []
    for session in STORE.sessions:
        if session["student_id"].upper() == student["student_id"].upper():
            try:
                start = parse_datetime(session["start"])
            except (TypeError, ValueError):
                return error("invalid_request", "A session has an invalid start date")
            unique.setdefault(session["session_id"].upper(), (session, start))

    for session, start in unique.values():
        if status == "upcoming":
            if session["status"] == "scheduled" and start >= current:
                parsed_sessions.append((session, start))
        elif status == "past":
            if start < current:
                parsed_sessions.append((session, start))
        else:
            parsed_sessions.append((session, start))
    parsed_sessions.sort(key=lambda item: item[1])
    return success({"sessions": [session_public(session) for session, _start in parsed_sessions]})


def get_progress(request, args):
    student, denied = authorize(request, args.get("student_id"))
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
            return error("invalid_request", "A progress entry has an invalid date")
        if start_date and entry_date < start_date:
            continue
        if end_date and entry_date > end_date:
            continue
        entries.append({
            "log_id": entry["log_id"],
            "student_id": student["student_id"],
            "date": entry_date.isoformat(),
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


def stem(token):
    if token.endswith("ing") and len(token) > 5:
        root = token[:-3]
        if root.endswith("ul"):
            return root + "e"
        if len(root) > 2 and root[-1] == root[-2]:
            return root[:-1]
        return root
    if token.endswith("ed") and len(token) > 4:
        root = token[:-2]
        return root + "e" if root.endswith("ul") else root
    if token.endswith("es") and len(token) > 4:
        return token[:-2]
    if token.endswith("s") and len(token) > 3:
        return token[:-1]
    return token


def search_faqs(request, args):
    query = args.get("query")
    if not query.strip():
        return error("invalid_request", "query is required")
    role = request.get("role")
    caller_id = request.get("caller_id")
    try:
        visible_students(caller_id, role)
    except ValueError as exc:
        return error("invalid_request", str(exc))
    except PermissionError:
        return error("forbidden", FORBIDDEN_MESSAGE)
    allowed_audiences = {
        "teen": {"all"},
        "parent": {"all"},
        "coach": {"all", "internal"}
    }
    eligible_faqs = [
        faq for faq in STORE.faqs
        if faq["audience"] in allowed_audiences[role]
    ]

    newest_by_question = {}
    for faq in eligible_faqs:
        question_key = " ".join(normalize(faq["question"]))
        updated_date = parse_date(faq["updated_at"])
        current = newest_by_question.get(question_key)
        if current is None or updated_date > current[0]:
            newest_by_question[question_key] = (updated_date, faq)

    query_tokens = [stem(token) for token in normalize(query) if token not in STOP_WORDS]
    query_normalized = " ".join(query_tokens)
    ranked = []
    for _updated_date, faq in newest_by_question.values():
        searchable = " ".join([faq["question"], faq["answer"], faq["category"]])
        tokens = [stem(token) for token in normalize(searchable) if token not in STOP_WORDS]
        matching = sum(1 for token in query_tokens if token in tokens)
        if not query_tokens or matching == 0:
            continue
        coverage = matching / len(query_tokens)
        if coverage < 0.6:
            continue
        question_normalized = " ".join(stem(token) for token in normalize(faq["question"]))
        score = coverage
        if query_normalized and query_normalized in question_normalized:
            score += 10
        if " ".join(stem(token) for token in normalize(query)) in question_normalized:
            score += 5
        ranked.append((score, _updated_date, faq))
    ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
    results = []
    for _score, _updated_date, faq in ranked:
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
        return error("invalid_request", "new_datetime must be an ISO 8601 datetime with a timezone")
    try:
        new_start = parse_datetime(new_datetime)
    except (TypeError, ValueError):
        return error("invalid_request", "new_datetime must be an ISO 8601 datetime with a timezone")

    session = find_session(session_id)
    if session is None:
        return error("forbidden", FORBIDDEN_MESSAGE)
    student, denied = authorize(request, session["student_id"])
    if denied:
        return denied

    current_time = now()
    if session["status"] != "scheduled":
        return error("invalid_request", "Only scheduled sessions can be rescheduled")
    try:
        current_start = parse_datetime(session["start"])
    except (TypeError, ValueError):
        return error("invalid_request", "The session has an invalid current start time")
    if current_start <= current_time:
        return error("invalid_request", "Only sessions with a future start time can be rescheduled")
    if current_start - current_time < timedelta(hours=RESCHEDULE_NOTICE_HOURS):
        return error("invalid_request", "The current session must be at least 12 hours away")
    if new_start - current_time < timedelta(hours=RESCHEDULE_NOTICE_HOURS):
        return error("invalid_request", "new_datetime must be at least 12 hours in the future")
    if new_start == current_start:
        return error("invalid_request", "new_datetime must differ from the current session time")

    new_date = new_start.astimezone(ASIA_KOLKATA_TIMEZONE).date()
    if WINTER_BREAK_START <= new_date <= WINTER_BREAK_END:
        return error("invalid_request", "Sessions cannot be rescheduled during the 30 December to 3 January winter break")

    new_end = new_start + timedelta(minutes=SESSION_DURATION_MINUTES)
    for existing in STORE.sessions:
        if existing["session_id"].upper() == session["session_id"].upper():
            continue
        if existing["status"] != "scheduled":
            continue
        same_student = existing["student_id"].upper() == student["student_id"].upper()
        same_mentor = (
            session.get("mentor_id") is not None
            and existing.get("mentor_id") == session.get("mentor_id")
        )
        if not same_student and not same_mentor:
            continue
        try:
            existing_start = parse_datetime(existing["start"])
            existing_duration = int(existing["duration_min"])
            if existing_duration <= 0:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            return error("invalid_request", "A scheduled session has invalid time or duration data")
        existing_end = existing_start + timedelta(minutes=existing_duration)
        if new_start < existing_end and existing_start < new_end:
            return error("invalid_request", "The new time overlaps another scheduled session")

    current_month = current_time.astimezone(ASIA_KOLKATA_TIMEZONE)
    reschedules_this_month = 0
    if os.path.exists(ACTION_LOG):
        with open(ACTION_LOG, "r", encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                action = json.loads(line)
                if action.get("action") != "reschedule_session":
                    continue
                if action.get("student_id") != student["student_id"]:
                    continue
                try:
                    action_time = parse_datetime(action["timestamp"]).astimezone(ASIA_KOLKATA_TIMEZONE)
                except (KeyError, TypeError, ValueError):
                    return error("invalid_request", "A reschedule log entry has an invalid timestamp")
                if (action_time.year, action_time.month) == (current_month.year, current_month.month):
                    reschedules_this_month += 1
    if reschedules_this_month >= MAX_MONTHLY_RESCHEDULES:
        return error("invalid_request", "The student has reached the limit of 3 reschedules in this month")

    normalized_new_start = new_start.isoformat()
    session["start"] = normalized_new_start
    STORE.append_action({
        "action": "reschedule_session",
        "timestamp": current_time.isoformat(),
        "caller_id": request.get("caller_id"),
        "role": request.get("role"),
        "session_id": session["session_id"],
        "student_id": student["student_id"],
        "old_datetime": current_start.isoformat(),
        "new_datetime": normalized_new_start
    })
    return success({"session": session_public(session)})


def escalate_to_coach(request, args):
    if not args["reason"].strip():
        return error("invalid_request", "reason is required")
    if not args["summary"].strip():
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
    if not args["text"].strip():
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


def matches_json_type(value, expected_type):
    if expected_type == "string":
        return isinstance(value, str)
    if expected_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected_type == "boolean":
        return isinstance(value, bool)
    if expected_type == "object":
        return isinstance(value, dict)
    if expected_type == "array":
        return isinstance(value, list)
    if expected_type == "null":
        return value is None
    return True


def validate_arguments(tool_name, args, request):
    schema = next(tool["arguments"] for tool in TOOL_DESCRIPTIONS if tool["name"] == tool_name)
    properties = schema.get("properties", {})

    if schema.get("additionalProperties") is False:
        extras = set(args) - set(properties)
        if extras:
            return error("invalid_request", "Unexpected argument(s): " + ", ".join(sorted(extras)))

    for name, value in args.items():
        property_schema = properties.get(name)
        if property_schema is None:
            continue
        expected_type = property_schema.get("type")
        if expected_type and not matches_json_type(value, expected_type):
            return error("invalid_request", "{} must be a {}".format(name, expected_type))
        allowed_values = property_schema.get("enum")
        if allowed_values is not None and value not in allowed_values:
            return error("invalid_request", "{} must be one of: {}".format(name, ", ".join(allowed_values)))

    missing = [name for name in schema.get("required", []) if name not in args]
    if "student_id" in missing:
        _, clarification = authorize(request, None)
        if clarification and clarification["error"]["code"] != "invalid_request":
            return clarification
    if missing:
        return error("invalid_request", "Missing required argument(s): " + ", ".join(missing))
    return None


app = FastAPI(
    title="Alcovia Tool Service",
    description="Privacy-preserving HTTP tools for the Alcovia assistant.",
)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(_request: Request, _exc: RequestValidationError):
    return JSONResponse(status_code=200, content=error("invalid_request", "The request body is not valid JSON"))


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    LOGGER.error(
        "Unhandled exception for %s %s",
        request.method,
        request.url.path,
        exc_info=(type(exc), exc, exc.__traceback__)
    )
    return JSONResponse(
        status_code=500,
        content=error("invalid_request", "The request could not be processed")
    )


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
    validation_error = validate_arguments(tool_name, args, request)
    if validation_error:
        return validation_error
    with STORE.lock:
        return HANDLERS[tool_name](request, args)


def run(host="127.0.0.1", port=8000):
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    host = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 8000
    run(host, port)
