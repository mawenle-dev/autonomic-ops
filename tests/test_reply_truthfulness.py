"""Reply text must match what the scheduler actually did.

1. a deduped submit answers with the existing task id, never with a new id that
   was never queued;
2. a queued submit says the task is queued, not that it is running.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from autonomic.chat import ChatService  # noqa: E402


def _reply(result, priority=70, intent="cleanup"):
    svc = object.__new__(ChatService)          # _format_reply needs no collaborators
    return svc._format_reply(intent, {}, result, priority)


class TestReplyTruthfulness(unittest.TestCase):
    def test_dedupe_reports_existing_task_and_does_not_claim_new_run(self):
        text = _reply({"status": "dedupe", "task_id": "t_existing1",
                       "requested_task_id": "t_phantom2"})
        self.assertIn("t_existing1", text)
        self.assertIn("未重复受理", text)
        self.assertNotIn("已进入 Worker 执行", text)

    def test_queue_says_queued_not_running(self):
        text = _reply({"status": "queue", "task_id": "t_q1",
                       "decision": {"queue_position": 2}})
        self.assertIn("排队第 2 位", text)
        self.assertNotIn("已进入 Worker 执行", text)

    def test_submit_says_running(self):
        text = _reply({"status": "submit", "task_id": "t_run1"})
        self.assertIn("已进入 Worker 执行", text)


if __name__ == "__main__":
    unittest.main()
