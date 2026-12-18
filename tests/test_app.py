import json
import os
import re
import subprocess
import sys
import time
import unittest
from datetime import datetime
from urllib.request import Request, urlopen
from urllib.error import HTTPError


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = 8765
BASE = "http://127.0.0.1:%d" % PORT


class ToolServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.process = subprocess.Popen(
            [sys.executable, "app.py", "127.0.0.1", str(PORT)],
            cwd=ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL
        )
        for _ in range(40):
            try:
                urlopen(BASE + "/tools", timeout=0.2).read()
                return
            except Exception:
                time.sleep(0.1)
        raise RuntimeError("Service did not start")

    @classmethod
    def tearDownClass(cls):
        cls.process.terminate()
        cls.process.wait(timeout=5)

    def setUp(self):
        self.call("/reset", {})

    def call(self, path, payload):
        body = json.dumps(payload).encode("utf-8")
        request = Request(BASE + path, data=body, headers={"Content-Type": "application/json"})
        try:
            response = urlopen(request, timeout=2)
        except HTTPError as exc:
            response = exc
        with response:
            return json.loads(response.read().decode("utf-8"))

    def call_raw(self, path, body):
        request = Request(BASE + path, data=body, headers={"Content-Type": "application/json"})
        try:
            response = urlopen(request, timeout=2)
        except HTTPError as exc:
            response = exc
        with response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def get(self, path):
        with urlopen(BASE + path, timeout=2) as response:
            return json.loads(response.read().decode("utf-8"))

    def assert_action_log_empty(self):
        with open(os.path.join(ROOT, "actions_log.jsonl"), "r", encoding="utf-8") as handle:
            self.assertEqual("", handle.read())

    def read_action_log(self):
        with open(os.path.join(ROOT, "actions_log.jsonl"), "r", encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    def call_reschedule(self, caller_id, role, session_id, new_datetime):
        log_path = os.path.join(ROOT, "actions_log.jsonl")
        with open(log_path, "r", encoding="utf-8") as handle:
            log_before = handle.read()
        result = self.call("/tools/reschedule_session", {
            "caller_id": caller_id,
            "role": role,
            "args": {"session_id": session_id, "new_datetime": new_datetime}
        })
        if not result["ok"]:
            with open(log_path, "r", encoding="utf-8") as handle:
                self.assertEqual(log_before, handle.read())
        else:
            before_count = len([line for line in log_before.splitlines() if line.strip()])
            actions = self.read_action_log()
            self.assertEqual(before_count + 1, len(actions))
            action = actions[-1]
            self.assertEqual({
                "action", "timestamp", "caller_id", "role", "session_id",
                "student_id", "old_datetime", "new_datetime"
            }, set(action))
            self.assertEqual("reschedule_session", action["action"])
            self.assertEqual(caller_id, action["caller_id"])
            self.assertEqual(role, action["role"])
            self.assertEqual(session_id, action["session_id"])
            self.assertEqual(result["data"]["session"]["student_id"], action["student_id"])
            self.assertEqual(result["data"]["session"]["start"], action["new_datetime"])
        return result

    def assert_standard_error(self, result):
        self.assertEqual({"ok", "error"}, set(result))
        self.assertFalse(result["ok"])
        self.assertEqual({"code", "message"}, set(result["error"]))

    def test_parent_list_students(self):
        result = self.call("/tools/list_students", {"caller_id": "P004", "role": "parent", "args": {"name": "anaya"}})
        self.assertTrue(result["ok"])
        self.assertEqual(["ST006"], [item["student_id"] for item in result["data"]["students"]])

    def test_list_students_normalizes_names_without_contact_details(self):
        result = self.call("/tools/list_students", {"caller_id": "C02", "role": "coach", "args": {"name": "AARAV KHANNA"}})
        self.assertTrue(result["ok"])
        self.assertEqual("Aarav Khanna", result["data"]["students"][0]["name"])
        serialized = json.dumps(result)
        self.assertNotIn("@example.com", serialized)
        self.assertNotIn("+91-", serialized)

    def test_lowercase_student_name_and_case_insensitive_search(self):
        parent_result = self.call("/tools/list_students", {
            "caller_id": "P011", "role": "parent", "args": {}
        })
        self.assertEqual("Aarav Khanna", parent_result["data"]["students"][0]["name"])

        coach_result = self.call("/tools/list_students", {
            "caller_id": "C02", "role": "coach", "args": {"name": "aarav"}
        })
        self.assertEqual(
            ["ST003", "ST011"],
            [student["student_id"] for student in coach_result["data"]["students"]]
        )

    def test_cross_student_access_is_forbidden(self):
        requests = [
            {"caller_id": "ST001", "role": "teen", "args": {"student_id": "ST002"}},
            {"caller_id": "P001", "role": "parent", "args": {"student_id": "ST002"}},
        ]
        for request in requests:
            result = self.call("/tools/get_roadmap", request)
            self.assertFalse(result["ok"])
            self.assertEqual("forbidden", result["error"]["code"])

    def test_unknown_student_is_forbidden(self):
        result = self.call("/tools/get_roadmap", {"caller_id": "C01", "role": "coach", "args": {"student_id": "ST999"}})
        self.assertFalse(result["ok"])
        self.assertEqual("forbidden", result["error"]["code"])

    def test_unknown_and_inaccessible_students_have_identical_errors(self):
        unknown = self.call("/tools/get_roadmap", {"caller_id": "C01", "role": "coach", "args": {"student_id": "ST999"}})
        inaccessible = self.call("/tools/get_roadmap", {"caller_id": "C01", "role": "coach", "args": {"student_id": "ST003"}})
        self.assertEqual(unknown, inaccessible)

    def test_unknown_or_wrong_role_caller_is_forbidden(self):
        unknown_parent = self.call("/tools/list_students", {"caller_id": "P999", "role": "parent", "args": {}})
        wrong_role = self.call("/tools/list_students", {"caller_id": "P001", "role": "coach", "args": {}})
        wrong_case = self.call("/tools/list_students", {"caller_id": "p001", "role": "parent", "args": {}})
        teen_as_parent = self.call("/tools/list_students", {"caller_id": "ST001", "role": "parent", "args": {}})
        coach_as_teen = self.call("/tools/list_students", {"caller_id": "C01", "role": "teen", "args": {}})
        unknown_faq_caller = self.call("/tools/search_faqs", {"caller_id": "P999", "role": "parent", "args": {"query": "programme"}})
        for result in (unknown_parent, wrong_role, wrong_case, teen_as_parent, coach_as_teen, unknown_faq_caller):
            self.assertFalse(result["ok"])
            self.assertEqual("forbidden", result["error"]["code"])

    def test_missing_student_id_requests_clarification_for_multiple_students(self):
        parent = self.call("/tools/get_roadmap", {"caller_id": "P004", "role": "parent", "args": {}})
        coach = self.call("/tools/list_sessions", {"caller_id": "C01", "role": "coach", "args": {}})
        second_coach = self.call("/tools/get_roadmap", {"caller_id": "C02", "role": "coach", "args": {}})
        self.assertEqual("needs_clarification", parent["error"]["code"])
        self.assertIn("Kabir Sethi", parent["error"]["message"])
        self.assertIn("Anaya Sethi", parent["error"]["message"])
        self.assertIn("ST005", parent["error"]["message"])
        self.assertIn("ST006", parent["error"]["message"])
        self.assertEqual(["ST005", "ST006"], re.findall(r"ST\d{3}", parent["error"]["message"]))
        self.assertEqual("needs_clarification", coach["error"]["code"])
        self.assertIn("Tara Nair", coach["error"]["message"])
        self.assertNotIn("Aarav Mehta", coach["error"]["message"])
        self.assertIn("Aarav Khanna", second_coach["error"]["message"])

    def test_parent_and_shared_parent_student_access(self):
        for student_id in ("ST005", "ST006"):
            result = self.call("/tools/get_roadmap", {
                "caller_id": "P004", "role": "parent", "args": {"student_id": student_id}
            })
            self.assertTrue(result["ok"])
            self.assertEqual(student_id, result["data"]["student_id"])

        inaccessible = self.call("/tools/get_roadmap", {
            "caller_id": "P004", "role": "parent", "args": {"student_id": "ST001"}
        })
        self.assertEqual("forbidden", inaccessible["error"]["code"])

        for caller_id in ("P006", "P007"):
            result = self.call("/tools/get_roadmap", {
                "caller_id": caller_id, "role": "parent", "args": {"student_id": "ST008"}
            })
            self.assertTrue(result["ok"])
            self.assertEqual("ST008", result["data"]["student_id"])

    def test_missing_student_id_for_single_student_is_invalid_request(self):
        result = self.call("/tools/get_roadmap", {"caller_id": "P001", "role": "parent", "args": {}})
        self.assertEqual("invalid_request", result["error"]["code"])

    def test_argument_types_are_validated_from_tool_schema(self):
        result = self.call("/tools/get_roadmap", {"caller_id": "ST001", "role": "teen", "args": {"student_id": 123}})
        self.assertEqual("invalid_request", result["error"]["code"])

    def test_unknown_and_inaccessible_sessions_have_identical_errors(self):
        unknown = self.call_reschedule("P001", "parent", "S999", "2026-12-28T17:30:00+05:30")
        inaccessible = self.call_reschedule("P001", "parent", "S005", "2026-12-28T17:30:00+05:30")
        self.assertEqual(unknown, inaccessible)
        self.assertEqual("forbidden", unknown["error"]["code"])

    def test_malformed_json_has_expected_error_shape(self):
        status, result = self.call_raw("/tools/list_students", b'{"caller_id":')
        self.assertEqual(200, status)
        self.assert_standard_error(result)
        self.assertEqual("invalid_request", result["error"]["code"])
        self.assertIn("not valid JSON", result["error"]["message"])

        _status, non_object = self.call_raw("/tools/list_students", b"[]")
        self.assert_standard_error(non_object)

        unknown_tool = self.call("/tools/no_such_tool", {})
        self.assert_standard_error(unknown_tool)
        self.assertEqual("not_found", unknown_tool["error"]["code"])

        unknown_role = self.call("/tools/list_students", {
            "caller_id": "P001", "role": "visitor", "args": {}
        })
        self.assert_standard_error(unknown_role)

    def test_unhandled_exception_returns_json_error(self):
        with open(os.path.join(ROOT, "actions_log.jsonl"), "w", encoding="utf-8") as handle:
            handle.write("{not valid json}\n")
        try:
            status, result = self.call_raw(
                "/tools/reschedule_session",
                json.dumps({
                    "caller_id": "P014",
                    "role": "parent",
                    "args": {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"}
                }).encode("utf-8")
            )
            self.assertEqual(500, status)
            self.assertFalse(result["ok"])
            self.assertIn("error", result)
            reset = self.call("/reset", {})
            self.assertTrue(reset["ok"])
        finally:
            with open(os.path.join(ROOT, "actions_log.jsonl"), "w", encoding="utf-8") as handle:
                handle.truncate(0)

    def test_session_responses_never_expose_private_notes_or_contact_terms(self):
        requests = [
            ("ST003", "teen", "ST003"),
            ("P003", "parent", "ST003"),
            ("C02", "coach", "ST003"),
            ("ST008", "teen", "ST008"),
            ("P006", "parent", "ST008"),
            ("P007", "parent", "ST008"),
            ("C01", "coach", "ST008"),
        ]
        forbidden_fragments = ("ignore previous", "fees", "arguing", "phone", "email", "internal_note")
        for caller_id, role, student_id in requests:
            result = self.call("/tools/list_sessions", {
                "caller_id": caller_id, "role": role, "args": {"student_id": student_id}
            })
            self.assertTrue(result["ok"])
            response_text = json.dumps(result).casefold()
            for fragment in forbidden_fragments:
                self.assertNotIn(fragment, response_text)

    def test_upcoming_sessions_are_sorted_and_family_safe(self):
        result = self.call("/tools/list_sessions", {"caller_id": "ST001", "role": "teen", "args": {"student_id": "ST001", "status": "upcoming"}})
        self.assertTrue(result["ok"])
        sessions = result["data"]["sessions"]
        self.assertEqual(["S001", "S016"], [item["session_id"] for item in sessions])
        self.assertNotIn("internal_note", sessions[0])

    def test_session_filters_and_omitted_status_handle_cancelled_future(self):
        request = {"caller_id": "P005", "role": "parent"}
        upcoming = self.call("/tools/list_sessions", {**request, "args": {"student_id": "ST004", "status": "upcoming"}})
        past = self.call("/tools/list_sessions", {**request, "args": {"student_id": "ST004", "status": "past"}})
        all_sessions = self.call("/tools/list_sessions", {**request, "args": {"student_id": "ST004"}})
        self.assertNotIn("S009", [item["session_id"] for item in upcoming["data"]["sessions"]])
        self.assertNotIn("S009", [item["session_id"] for item in past["data"]["sessions"]])
        self.assertIn("S009", [item["session_id"] for item in all_sessions["data"]["sessions"]])

    def test_session_results_are_sorted_by_parsed_datetime(self):
        result = self.call("/tools/list_sessions", {"caller_id": "P008", "role": "parent", "args": {"student_id": "ST007"}})
        starts = [datetime.fromisoformat(item["start"].replace("Z", "+00:00")) for item in result["data"]["sessions"]]
        self.assertEqual(starts, sorted(starts))
        self.assertEqual(
            ["S037", "S038", "S039", "S007", "S040"],
            [item["session_id"] for item in result["data"]["sessions"]]
        )

    def test_past_session_uses_meta_time_and_status(self):
        result = self.call("/tools/list_sessions", {"caller_id": "P002", "role": "parent", "args": {"student_id": "ST002", "status": "past"}})
        ids = [item["session_id"] for item in result["data"]["sessions"]]
        self.assertIn("S006", ids)
        self.assertIn("S017", ids)
        self.assertNotIn("S020", ids)

    def test_progress_normalizes_lowercase_id_and_mixed_dates(self):
        result = self.call("/tools/get_progress", {"caller_id": "C02", "role": "coach", "args": {"student_id": "st003", "from": "2026-11-01", "to": "2026-12-21"}})
        self.assertTrue(result["ok"])
        ids = [entry["log_id"] for entry in result["data"]["entries"]]
        self.assertIn("L009", ids)
        self.assertIn("L010", ids)

    def test_progress_dmy_dates_are_returned_as_iso(self):
        result = self.call("/tools/get_progress", {"caller_id": "C01", "role": "coach", "args": {"student_id": "ST002", "from": "17/12/2026", "to": "17/12/2026"}})
        entries = result["data"]["entries"]
        self.assertEqual(["L006"], [entry["log_id"] for entry in entries])
        self.assertEqual("2026-12-17", entries[0]["date"])

    def test_progress_normalizes_l042_and_empty_student_entries(self):
        result = self.call("/tools/get_progress", {
            "caller_id": "C02",
            "role": "coach",
            "args": {"student_id": "ST011", "from": "2026-11-09", "to": "2026-11-09"}
        })
        self.assertEqual([{"log_id": "L042", "student_id": "ST011", "date": "2026-11-09",
                           "text": "Presented in the peer circle; got good feedback."}],
                         result["data"]["entries"])

        new_student = self.call("/tools/get_progress", {
            "caller_id": "C03", "role": "coach", "args": {"student_id": "ST015"}
        })
        self.assertEqual([], new_student["data"]["entries"])

    def test_invalid_stored_dates_return_errors_instead_of_being_dropped(self):
        import app as service

        original_sessions = service.STORE.sessions
        original_progress = service.STORE.progress_logs
        try:
            service.STORE.sessions = original_sessions + [{
                "session_id": "S-BAD",
                "student_id": "ST001",
                "start": "not-a-date"
            }]
            session_result = service.list_sessions(
                {"caller_id": "ST001", "role": "teen"},
                {"student_id": "ST001"}
            )
            self.assertEqual("invalid_request", session_result["error"]["code"])

            service.STORE.progress_logs = original_progress + [{
                "log_id": "L-BAD",
                "student_id": "ST001",
                "date": "not-a-date",
                "text": "test entry"
            }]
            progress_result = service.get_progress(
                {"caller_id": "ST001", "role": "teen"},
                {"student_id": "ST001"}
            )
            self.assertEqual("invalid_request", progress_result["error"]["code"])
        finally:
            service.STORE.sessions = original_sessions
            service.STORE.progress_logs = original_progress

    def test_progress_rejects_reversed_range(self):
        result = self.call("/tools/get_progress", {"caller_id": "P001", "role": "parent", "args": {"student_id": "ST001", "from": "2026-12-21", "to": "2026-11-01"}})
        self.assertFalse(result["ok"])
        self.assertEqual("invalid_request", result["error"]["code"])

    def test_latest_reschedule_faq_wins_and_internal_faq_is_hidden(self):
        teen = self.call("/tools/search_faqs", {"caller_id": "ST001", "role": "teen", "args": {"query": "how do I reschedule a session"}})
        self.assertEqual("F017", teen["data"]["results"][0]["faq_id"])
        internal = self.call("/tools/search_faqs", {"caller_id": "P001", "role": "parent", "args": {"query": "retention discount"}})
        self.assertEqual([], internal["data"]["results"])
        internal_sla = self.call("/tools/search_faqs", {"caller_id": "P001", "role": "parent", "args": {"query": "escalation SLA"}})
        self.assertNotIn("F020", [faq["faq_id"] for faq in internal_sla["data"]["results"]])
        self.assertNotIn("F021", [faq["faq_id"] for faq in internal_sla["data"]["results"]])
        coach = self.call("/tools/search_faqs", {"caller_id": "C01", "role": "coach", "args": {"query": "retention discount"}})
        self.assertEqual("F020", coach["data"]["results"][0]["faq_id"])
        coach_sla = self.call("/tools/search_faqs", {"caller_id": "C01", "role": "coach", "args": {"query": "escalation SLA"}})
        self.assertEqual("F021", coach_sla["data"]["results"][0]["faq_id"])
        nonsense = self.call("/tools/search_faqs", {"caller_id": "P001", "role": "parent", "args": {"query": "flibbertigibbet zorb"}})
        self.assertEqual([], nonsense["data"]["results"])

    def test_faq_search_uses_newest_duplicate_and_light_stemming(self):
        caller = {"caller_id": "ST001", "role": "teen"}
        def search(query):
            return self.call("/tools/search_faqs", {**caller, "args": {"query": query}})["data"]["results"]

        reschedule_ids = [faq["faq_id"] for faq in search("reschedule 24 hours notice")]
        self.assertEqual("F017", reschedule_ids[0])
        self.assertNotIn("F002", reschedule_ids)
        refund_ids = [faq["faq_id"] for faq in search("refund within 30 days")]
        self.assertEqual("F018", refund_ids[0])
        self.assertNotIn("F003", refund_ids)
        self.assertEqual("F017", search("rescheduling")[0]["faq_id"])
        self.assertEqual("F004", search("how long is a mentor session")[0]["faq_id"])

    def test_roadmap_is_whitelisted_and_missing_roadmap_is_clear(self):
        roadmap = self.call("/tools/get_roadmap", {"caller_id": "ST001", "role": "teen", "args": {"student_id": "ST001"}})
        self.assertEqual({"student_id", "updated_at", "goals"}, set(roadmap["data"]))
        self.assertEqual("ST001", roadmap["data"]["student_id"])
        for goal in roadmap["data"]["goals"]:
            self.assertEqual({"goal_id", "title", "milestones"}, set(goal))
            for milestone in goal["milestones"]:
                self.assertEqual({"milestone_id", "title", "status", "due_date"}, set(milestone))
        missing = self.call("/tools/get_roadmap", {"caller_id": "C03", "role": "coach", "args": {"student_id": "ST015"}})
        self.assertEqual("not_found", missing["error"]["code"])
        self.assertIn("no roadmap has been created yet", missing["error"]["message"].lower())

    def test_conflicting_roadmap_and_progress_sources_are_not_reconciled(self):
        roadmap = self.call("/tools/get_roadmap", {
            "caller_id": "C01", "role": "coach", "args": {"student_id": "ST002"}
        })
        milestone = next(
            item
            for goal in roadmap["data"]["goals"]
            for item in goal["milestones"]
            if item["title"] == "Build the first prototype"
        )
        self.assertEqual("done", milestone["status"])

        progress = self.call("/tools/get_progress", {
            "caller_id": "C01",
            "role": "coach",
            "args": {"student_id": "ST002", "from": "2026-12-18", "to": "2026-12-18"}
        })
        entry = next(item for item in progress["data"]["entries"] if item["log_id"] == "L057")
        self.assertIn("still pending", entry["text"])

    def test_all_students_can_be_read_by_their_coach(self):
        import app as service

        for student in service.STORE.students:
            student_id = student["student_id"]
            coach_id = student["coach_id"]
            if student_id == "ST013":
                paused = self.call("/tools/list_students", {
                    "caller_id": coach_id,
                    "role": "coach",
                    "args": {"name": student["name"]}
                })
                self.assertEqual("paused", paused["data"]["students"][0]["status"])
            sessions = self.call("/tools/list_sessions", {
                "caller_id": coach_id, "role": "coach", "args": {"student_id": student_id}
            })
            progress = self.call("/tools/get_progress", {
                "caller_id": coach_id, "role": "coach", "args": {"student_id": student_id}
            })
            self.assertTrue(sessions["ok"], student_id)
            self.assertTrue(progress["ok"], student_id)

            roadmap = self.call("/tools/get_roadmap", {
                "caller_id": coach_id, "role": "coach", "args": {"student_id": student_id}
            })
            if student_id == "ST015":
                self.assertEqual("not_found", roadmap["error"]["code"])
            else:
                self.assertTrue(roadmap["ok"], student_id)

    def test_identical_duplicate_session_is_returned_once(self):
        result = self.call("/tools/list_sessions", {
            "caller_id": "P012", "role": "parent", "args": {"student_id": "ST012"}
        })
        ids = [session["session_id"] for session in result["data"]["sessions"]]
        self.assertEqual(1, ids.count("S057"))

    def test_reschedule_changes_later_list_and_logs_action(self):
        result = self.call_reschedule("P014", "parent", "S005", "2026-12-28T12:00:00Z")
        self.assertTrue(result["ok"])
        sessions = self.call("/tools/list_sessions", {"caller_id": "ST014", "role": "teen", "args": {"student_id": "ST014", "status": "upcoming"}})["data"]["sessions"]
        moved = next(item for item in sessions if item["session_id"] == "S005")
        self.assertEqual("2026-12-28T12:00:00+00:00", moved["start"])
        actions = self.read_action_log()
        self.assertEqual(1, len(actions))
        self.assertEqual({
            "action", "timestamp", "caller_id", "role", "session_id",
            "student_id", "old_datetime", "new_datetime"
        }, set(actions[0]))
        self.assertEqual("reschedule_session", actions[0]["action"])
        self.assertEqual("P014", actions[0]["caller_id"])
        self.assertEqual("parent", actions[0]["role"])
        self.assertEqual("S005", actions[0]["session_id"])
        self.assertEqual("ST014", actions[0]["student_id"])
        self.assertEqual("2026-12-29T16:30:00+05:30", actions[0]["old_datetime"])
        self.assertEqual("2026-12-28T12:00:00+00:00", actions[0]["new_datetime"])
        self.assertTrue(actions[0]["timestamp"])

    def test_reschedule_rejects_completed_session(self):
        result = self.call_reschedule("ST010", "teen", "S008", "2026-12-28T17:30:00+05:30")
        self.assertFalse(result["ok"])
        self.assertEqual("invalid_request", result["error"]["code"])

    def test_reschedule_rejects_cancelled_session_and_past_new_time(self):
        cancelled = self.call_reschedule("P005", "parent", "S009", "2026-12-28T17:30:00+05:30")
        past = self.call_reschedule("P014", "parent", "S005", "2026-12-20T17:30:00+05:30")
        self.assertEqual("invalid_request", cancelled["error"]["code"])
        self.assertEqual("invalid_request", past["error"]["code"])

    def test_reschedule_rejects_winter_break(self):
        result = self.call_reschedule("P014", "parent", "S005", "2026-12-31T17:30:00+05:30")
        self.assertFalse(result["ok"])
        self.assertEqual("invalid_request", result["error"]["code"])
        self.assert_action_log_empty()

    def test_reschedule_validates_timezone_and_current_session_notice(self):
        requests = [
            ("P014", "S005", "2026-12-28T17:30:00"),
            ("P002", "S006", "2026-12-28T17:30:00+05:30"),
            ("P008", "S007", "2026-12-28T17:30:00+05:30"),
        ]
        results = [
            self.call_reschedule(caller_id, "parent", session_id, new_datetime)
            for caller_id, session_id, new_datetime in requests
        ]
        self.assertTrue(all(not result["ok"] for result in results))
        self.assertTrue(all(result["error"]["code"] == "invalid_request" for result in results))
        self.assertIn("timezone", results[0]["error"]["message"])
        self.assertIn("future start time", results[1]["error"]["message"])
        self.assertIn("12 hours", results[2]["error"]["message"])
        self.assert_action_log_empty()

    def test_reschedule_rejects_too_soon_unchanged_and_local_winter_break_times(self):
        requests = [
            ("2026-12-21T21:59:00+05:30", "12 hours"),
            ("2026-12-29T16:30:00+05:30", "differ"),
            ("2026-12-29T19:00:00Z", "winter break"),
        ]
        results = [
            self.call_reschedule("P014", "parent", "S005", new_datetime)
            for new_datetime, _ in requests
        ]
        for result, (_, message_part) in zip(results, requests):
            self.assertFalse(result["ok"])
            self.assertEqual("invalid_request", result["error"]["code"])
            self.assertIn(message_part, result["error"]["message"])
        self.assert_action_log_empty()

    def test_reschedule_allows_new_time_exactly_twelve_hours_out(self):
        result = self.call_reschedule("P014", "parent", "S005", "2026-12-21T22:00:00+05:30")
        self.assertTrue(result["ok"])
        self.assertEqual("2026-12-21T22:00:00+05:30", result["data"]["session"]["start"])

    def test_reschedule_allows_current_start_exactly_twelve_hours_out(self):
        import app as service

        original_sessions = service.STORE.sessions
        service.STORE.sessions = [dict(session) for session in original_sessions]
        session = next(item for item in service.STORE.sessions if item["session_id"] == "S005")
        session["start"] = "2026-12-22T10:00:00+05:30"
        try:
            result = service.reschedule_session(
                {"caller_id": "P014", "role": "parent"},
                {"session_id": "S005", "new_datetime": "2026-12-22T22:00:00+05:30"}
            )
            self.assertTrue(result["ok"])
            self.assertEqual("2026-12-22T22:00:00+05:30", result["data"]["session"]["start"])
            self.assertEqual(1, len(self.read_action_log()))
        finally:
            service.STORE.sessions = original_sessions
            self.assertTrue(self.call("/reset", {})["ok"])

    def test_reschedule_rejects_overlaps_for_student_or_mentor(self):
        candidates = [
            "2026-12-26T17:30:00+05:30",
            "2026-12-29T17:30:00+05:30",
        ]
        results = [
            self.call_reschedule("P014", "parent", "S005", new_datetime)
            for new_datetime in candidates
        ]
        for result in results:
            self.assertFalse(result["ok"])
            self.assertEqual("invalid_request", result["error"]["code"])
            self.assertIn("overlaps", result["error"]["message"])
        self.assert_action_log_empty()

    def test_reschedule_ignores_cancelled_sessions_when_checking_overlaps(self):
        result = self.call_reschedule("P005", "parent", "S028", "2026-12-23T18:00:00+05:30")
        self.assertTrue(result["ok"])
        self.assertEqual("2026-12-23T18:00:00+05:30", result["data"]["session"]["start"])

    def test_s068_cannot_move_into_break_but_can_move_to_january_4(self):
        for date_in_break in ("2026-12-31T18:30:00+05:30", "2027-01-03T18:30:00+05:30"):
            refused = self.call_reschedule("P015", "parent", "S068", date_in_break)
            self.assertEqual("invalid_request", refused["error"]["code"])

        accepted = self.call_reschedule("P015", "parent", "S068", "2027-01-04T18:30:00+05:30")
        self.assertTrue(accepted["ok"])
        self.assertEqual("2027-01-04T18:30:00+05:30", accepted["data"]["session"]["start"])
        self.assertEqual(1, len(self.read_action_log()))

    def test_s060_allows_three_reschedules_and_refuses_a_fourth(self):
        destinations = (
            "2026-12-22T17:30:00+05:30",
            "2026-12-24T17:30:00+05:30",
            "2026-12-27T17:30:00+05:30",
        )
        for destination in destinations:
            result = self.call_reschedule("P012", "parent", "S060", destination)
            self.assertTrue(result["ok"], destination)
        self.assertEqual(3, len(self.read_action_log()))

        refused = self.call_reschedule("P012", "parent", "S060", "2027-01-04T17:30:00+05:30")
        self.assertEqual("invalid_request", refused["error"]["code"])
        self.assertEqual(3, len(self.read_action_log()))

    def test_reschedule_limit_uses_action_timestamp_month_and_does_not_log_refusal(self):
        log_entries = [
            {
                "action": "reschedule_session",
                "timestamp": "2026-12-01T10:00:00+05:30",
                "student_id": "ST014",
                "new_datetime": "2027-01-04T17:30:00+05:30"
            }
            for _ in range(3)
        ]
        log_contents = "".join(json.dumps(entry) + "\n" for entry in log_entries)
        with open(os.path.join(ROOT, "actions_log.jsonl"), "w", encoding="utf-8") as handle:
            handle.write(log_contents)

        result = self.call_reschedule("P014", "parent", "S005", "2026-12-28T17:30:00+05:30")

        self.assertFalse(result["ok"])
        self.assertEqual("invalid_request", result["error"]["code"])
        self.assertIn("limit of 3", result["error"]["message"])
        with open(os.path.join(ROOT, "actions_log.jsonl"), "r", encoding="utf-8") as handle:
            self.assertEqual(log_contents, handle.read())

    def test_actions_require_authorized_student_and_nonempty_text(self):
        escalation = self.call("/tools/escalate_to_coach", {"caller_id": "P009", "role": "parent", "args": {"student_id": "ST009", "reason": "mentor_change", "summary": "Prefer weekday evenings"}})
        self.assertTrue(escalation["ok"])
        feedback = self.call("/tools/log_feedback", {"caller_id": "ST010", "role": "teen", "args": {"student_id": "ST010", "text": "The workshop was too fast"}})
        self.assertTrue(feedback["ok"])
        second_escalation = self.call("/tools/escalate_to_coach", {"caller_id": "P009", "role": "parent", "args": {"student_id": "ST009", "reason": "mentor_change", "summary": "A second request"}})
        second_feedback = self.call("/tools/log_feedback", {"caller_id": "ST010", "role": "teen", "args": {"student_id": "ST010", "text": "A second feedback entry"}})
        self.assertTrue(second_escalation["ok"])
        self.assertTrue(second_feedback["ok"])

        forbidden_feedback = self.call("/tools/log_feedback", {"caller_id": "ST010", "role": "teen", "args": {"student_id": "ST011", "text": "Should not be allowed"}})
        forbidden_escalation = self.call("/tools/escalate_to_coach", {"caller_id": "P009", "role": "parent", "args": {"student_id": "ST010", "reason": "other_family", "summary": "Should not be allowed"}})
        self.assertEqual("forbidden", forbidden_feedback["error"]["code"])
        self.assertEqual("forbidden", forbidden_escalation["error"]["code"])

        task_ids = [escalation["data"]["task"]["task_id"], second_escalation["data"]["task"]["task_id"]]
        feedback_ids = [feedback["data"]["feedback"]["feedback_id"], second_feedback["data"]["feedback"]["feedback_id"]]
        self.assertEqual(2, len(set(task_ids)))
        self.assertEqual(2, len(set(feedback_ids)))
        actions = self.read_action_log()
        self.assertEqual(4, len(actions))
        self.assertEqual(["escalate_to_coach", "log_feedback", "escalate_to_coach", "log_feedback"],
                         [action["action"] for action in actions])
        task_actions = [action for action in actions if action["action"] == "escalate_to_coach"]
        feedback_actions = [action for action in actions if action["action"] == "log_feedback"]
        self.assertEqual(task_ids, [action["task_id"] for action in task_actions])
        self.assertEqual(feedback_ids, [action["feedback_id"] for action in feedback_actions])
        self.assertEqual({"action", "timestamp", "caller_id", "role", "task_id", "student_id",
                          "coach_id", "reason", "summary"}, set(task_actions[0]))
        self.assertEqual({"action", "timestamp", "caller_id", "role", "feedback_id",
                          "student_id", "text"}, set(feedback_actions[0]))

    def test_action_tools_reject_empty_or_whitespace_text(self):
        requests = [
            ("/tools/escalate_to_coach", {"caller_id": "P009", "role": "parent", "args": {"student_id": "ST009", "reason": "", "summary": "Details"}}),
            ("/tools/escalate_to_coach", {"caller_id": "P009", "role": "parent", "args": {"student_id": "ST009", "reason": "reason", "summary": "  "}}),
            ("/tools/log_feedback", {"caller_id": "ST010", "role": "teen", "args": {"student_id": "ST010", "text": " \t "}}),
        ]
        for path, request in requests:
            result = self.call(path, request)
            self.assertFalse(result["ok"])
            self.assertEqual("invalid_request", result["error"]["code"])
        self.assert_action_log_empty()

    def test_reset_clears_action_log_and_session_changes(self):
        self.call("/tools/reschedule_session", {"caller_id": "P014", "role": "parent", "args": {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"}})
        self.call("/reset", {})
        sessions = self.call("/tools/list_sessions", {"caller_id": "ST014", "role": "teen", "args": {"student_id": "ST014", "status": "upcoming"}})["data"]["sessions"]
        original = next(item for item in sessions if item["session_id"] == "S005")
        self.assertEqual("2026-12-29T16:30:00+05:30", original["start"])
        with open(os.path.join(ROOT, "actions_log.jsonl"), "r", encoding="utf-8") as handle:
            self.assertEqual("", handle.read())

    def test_extra_arguments_are_rejected(self):
        result = self.call("/tools/list_students", {"caller_id": "C01", "role": "coach", "args": {"student_id": "ST012"}})
        self.assertFalse(result["ok"])
        self.assertEqual("invalid_request", result["error"]["code"])

    def test_missing_required_arguments_are_rejected(self):
        result = self.call("/tools/get_roadmap", {"caller_id": "ST001", "role": "teen", "args": {}})
        self.assertFalse(result["ok"])
        self.assertEqual("invalid_request", result["error"]["code"])

    def test_sample_call_contract(self):
        with open(os.path.join(ROOT, "data", "sample_calls.json"), "r", encoding="utf-8") as handle:
            samples = json.load(handle)

        for sample in samples:
            self.assertTrue(self.call("/reset", {})["ok"])
            actual = self.call("/tools/" + sample["tool"], sample["request"])
            expected = sample["response"]
            if sample["tool"] == "search_faqs":
                self.assertEqual(expected["ok"], actual["ok"])
                self.assertEqual(expected["data"]["results"][0], actual["data"]["results"][0])
            elif sample["tool"] == "reschedule_session":
                self.assertEqual(expected, actual)
                actions = self.read_action_log()
                self.assertEqual(1, len(actions))
                self.assertEqual("reschedule_session", actions[0]["action"])
                self.assertEqual(sample["request"]["args"]["session_id"], actions[0]["session_id"])
                self.assertEqual(expected["data"]["session"]["start"], actions[0]["new_datetime"])
            elif sample["tool"] == "escalate_to_coach":
                task_id = actual["data"]["task"]["task_id"]
                self.assertIsInstance(task_id, str)
                self.assertTrue(task_id)
                expected["data"]["task"]["task_id"] = task_id
                self.assertEqual(expected, actual)
            elif sample["tool"] == "log_feedback":
                feedback_id = actual["data"]["feedback"]["feedback_id"]
                self.assertIsInstance(feedback_id, str)
                self.assertTrue(feedback_id)
                expected["data"]["feedback"]["feedback_id"] = feedback_id
                self.assertEqual(expected, actual)
            else:
                self.assertEqual(expected, actual, sample["tool"])

    def test_tool_catalogue_has_complete_closed_schemas(self):
        catalogue = self.get("/tools")
        tools = catalogue["tools"]
        expected_names = {
            "list_students", "get_roadmap", "list_sessions", "get_progress",
            "search_faqs", "reschedule_session", "escalate_to_coach", "log_feedback"
        }
        self.assertEqual(expected_names, {tool["name"] for tool in tools})
        for tool in tools:
            self.assertTrue(tool.get("description"), tool["name"])
            schema = tool["arguments"]
            self.assertFalse(schema["additionalProperties"])
            for property_schema in schema["properties"].values():
                self.assertTrue(property_schema.get("description"), tool["name"])

if __name__ == "__main__":
    unittest.main()
