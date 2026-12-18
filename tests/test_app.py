import json
import os
import subprocess
import sys
import time
import unittest
from urllib.request import Request, urlopen


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = 8765
BASE = "http://127.0.0.1:%d" % PORT


class ToolServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.process = subprocess.Popen(
            [sys.executable, "app.py", "0.0.0.0", str(PORT)],
            cwd=ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True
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
        with urlopen(request, timeout=2) as response:
            return json.loads(response.read().decode("utf-8"))

    def test_parent_list_students(self):
        result = self.call("/tools/list_students", {"caller_id": "P004", "role": "parent", "args": {"name": "anaya"}})
        self.assertTrue(result["ok"])
        self.assertEqual(["ST006"], [item["student_id"] for item in result["data"]["students"]])

    def test_cross_student_access_is_forbidden(self):
        result = self.call("/tools/get_roadmap", {"caller_id": "P001", "role": "parent", "args": {"student_id": "ST002"}})
        self.assertFalse(result["ok"])
        self.assertEqual("forbidden", result["error"]["code"])

    def test_unknown_student_is_not_found(self):
        result = self.call("/tools/get_roadmap", {"caller_id": "C01", "role": "coach", "args": {"student_id": "ST999"}})
        self.assertFalse(result["ok"])
        self.assertEqual("not_found", result["error"]["code"])

    def test_upcoming_sessions_are_sorted_and_family_safe(self):
        result = self.call("/tools/list_sessions", {"caller_id": "ST001", "role": "teen", "args": {"student_id": "ST001", "status": "upcoming"}})
        self.assertTrue(result["ok"])
        sessions = result["data"]["sessions"]
        self.assertEqual(["S001", "S016"], [item["session_id"] for item in sessions])
        self.assertNotIn("internal_note", sessions[0])

    def test_past_session_uses_meta_time_and_status(self):
        result = self.call("/tools/list_sessions", {"caller_id": "P002", "role": "parent", "args": {"student_id": "ST002", "status": "past"}})
        ids = [item["session_id"] for item in result["data"]["sessions"]]
        self.assertIn("S006", ids)
        self.assertIn("S017", ids)

    def test_progress_normalizes_lowercase_id_and_mixed_dates(self):
        result = self.call("/tools/get_progress", {"caller_id": "C02", "role": "coach", "args": {"student_id": "st003", "from": "2026-11-01", "to": "2026-12-21"}})
        self.assertTrue(result["ok"])
        ids = [entry["log_id"] for entry in result["data"]["entries"]]
        self.assertIn("L009", ids)
        self.assertIn("L010", ids)

    def test_progress_rejects_reversed_range(self):
        result = self.call("/tools/get_progress", {"caller_id": "P001", "role": "parent", "args": {"student_id": "ST001", "from": "2026-12-21", "to": "2026-11-01"}})
        self.assertFalse(result["ok"])
        self.assertEqual("invalid_request", result["error"]["code"])

    def test_latest_reschedule_faq_wins_and_internal_faq_is_hidden(self):
        teen = self.call("/tools/search_faqs", {"caller_id": "ST001", "role": "teen", "args": {"query": "how do I reschedule a session"}})
        self.assertEqual("F017", teen["data"]["results"][0]["faq_id"])
        internal = self.call("/tools/search_faqs", {"caller_id": "P001", "role": "parent", "args": {"query": "retention discount"}})
        self.assertEqual([], internal["data"]["results"])
        coach = self.call("/tools/search_faqs", {"caller_id": "C01", "role": "coach", "args": {"query": "retention discount"}})
        self.assertEqual("F020", coach["data"]["results"][0]["faq_id"])

    def test_reschedule_changes_later_list_and_logs_action(self):
        result = self.call("/tools/reschedule_session", {"caller_id": "P014", "role": "parent", "args": {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"}})
        self.assertTrue(result["ok"])
        sessions = self.call("/tools/list_sessions", {"caller_id": "ST014", "role": "teen", "args": {"student_id": "ST014", "status": "upcoming"}})["data"]["sessions"]
        moved = next(item for item in sessions if item["session_id"] == "S005")
        self.assertEqual("2026-12-28T17:30:00+05:30", moved["start"])
        with open(os.path.join(ROOT, "actions_log.jsonl"), "r", encoding="utf-8") as handle:
            actions = [json.loads(line) for line in handle if line.strip()]
        self.assertEqual("reschedule_session", actions[-1]["action"])

    def test_reschedule_rejects_completed_session(self):
        result = self.call("/tools/reschedule_session", {"caller_id": "ST010", "role": "teen", "args": {"session_id": "S008", "new_datetime": "2026-12-28T17:30:00+05:30"}})
        self.assertFalse(result["ok"])
        self.assertEqual("invalid_request", result["error"]["code"])

    def test_reschedule_rejects_winter_break(self):
        result = self.call("/tools/reschedule_session", {"caller_id": "P014", "role": "parent", "args": {"session_id": "S005", "new_datetime": "2026-12-31T17:30:00+05:30"}})
        self.assertFalse(result["ok"])
        self.assertEqual("invalid_request", result["error"]["code"])

    def test_actions_require_authorized_student_and_nonempty_text(self):
        escalation = self.call("/tools/escalate_to_coach", {"caller_id": "P009", "role": "parent", "args": {"student_id": "ST009", "reason": "mentor_change", "summary": "Prefer weekday evenings"}})
        self.assertTrue(escalation["ok"])
        feedback = self.call("/tools/log_feedback", {"caller_id": "ST010", "role": "teen", "args": {"student_id": "ST010", "text": "The workshop was too fast"}})
        self.assertTrue(feedback["ok"])
        forbidden = self.call("/tools/log_feedback", {"caller_id": "ST010", "role": "teen", "args": {"student_id": "ST011", "text": "Should not be allowed"}})
        self.assertEqual("forbidden", forbidden["error"]["code"])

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


if __name__ == "__main__":
    unittest.main()
