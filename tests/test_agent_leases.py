"""SQLite resume and ownership regressions for host agent reservations."""
import os
from pathlib import Path
import tempfile
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import unittest
from uuid import uuid4

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'TOOLS/runtime_manager/src'))

from ekb_model_runtime.run_manager.common import RunManagerError
from ekb_model_runtime.run_manager.process import process_identity
from ekb_model_runtime.run_manager.storage import Store
from ekb_model_runtime.run_manager.task_runs import TaskRuns


class AgentLeases(unittest.TestCase):
    def setUp(self):
        storage = tempfile.TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        self.path = Path(storage.name)
        self.ws = str(self.path.resolve())
        self.manager = SimpleNamespace(store=Store(self.path), registry={"adaptive_dispatch": True})
        self.limit = 3
        self.manager.capacity = lambda: {"suggested_agent_limit": self.limit, "reasons": []}
        self.tasks = TaskRuns(self.manager)
        self.id = self.open_task()
        self.unit = self.token()

    def open_task(self):
        task = self.token()
        with self.manager.store.connect() as db:
            db.execute("INSERT INTO task_runs VALUES(?,?,'OPEN',NULL,?,NULL,NULL,0)", (task,self.ws,self.token()))
        return task

    def token(self):
        return uuid4().hex

    def action(self, action, token=None, task=None, **fields):
        return self.tasks.operation(action, self.ws, task or self.id, agent_lease_id=token, **fields)

    def claim(self, key="doc", token=None, task=None):
        return self.action("claim_agent", token or self.unit, task=task, work_key=key)

    def expire(self):
        with self.manager.store.connect() as db:
            db.execute("UPDATE agent_leases SET expires=0 WHERE id=?", (self.unit,))

    def test_shared_slots_and_writer_across_tasks(self):
        self.assertTrue(self.claim()["granted"])
        other = self.open_task()
        self.assertEqual(self.claim("DOC", self.token(), other)["reason"], "WORK_KEY_BUSY")
        for key in ("two","three"):
            self.assertTrue(self.claim(key, self.token(), other)["granted"])
        self.assertEqual(self.claim("four", self.token())["reason"], "AGENT_CAPACITY")
        self.assertEqual(self.action("inspect")["agents"]["available"], 0)

    def test_reconnect_idempotence_fences_old_token_and_wrong_owner(self):
        first = self.claim()["lease"]
        self.tasks = TaskRuns(self.manager)
        self.assertEqual(self.claim()["lease"], first)
        with self.assertRaisesRegex(RunManagerError,"KEY_MISMATCH"):
            self.claim("different")
        with self.assertRaisesRegex(RunManagerError,"TASK_MISMATCH"):
            self.action("release_agent", self.unit, task=self.open_task())
        self.assertEqual(self.action("release_agent", self.unit)["lease"]["state"],"RELEASED")
        self.assertEqual(self.claim()["reason"],"AGENT_LEASE_FINISHED")
        self.assertTrue(self.claim(token=self.token())["granted"])

    def test_no_overbooking_under_pressure(self):
        self.claim()
        self.limit = 0
        self.assertFalse(self.claim("two", self.token())["granted"])
        self.assertTrue(self.action("heartbeat_agent", self.unit)["granted"])
        self.assertEqual(self.action("release_agent", self.unit, reason="quota")["lease"]["state"],"RELEASED")
        self.assertEqual(self.action("inspect")["agents"]["recent_closed"][0]["reason"], "quota")

    def test_competing_claims_share_one_device_limit(self):
        keys = [self.token() for _ in range(12)]
        with ThreadPoolExecutor(6) as workers:
            answers = list(workers.map(lambda key: self.claim(key, key), keys))
        self.assertEqual(sum(answer["granted"] for answer in answers), 3)
        self.assertEqual(self.action("inspect")["agents"]["global_active"], 3)

    def test_expiry_with_inflight_holds_owner_until_return(self):
        self.claim()
        call = self.token()
        owner = process_identity(os.getpid())
        with self.assertRaisesRegex(RunManagerError,"KEY_MISMATCH"):
            self.action("enter", self.unit, call_id=call, identity=owner, work_key="wrong")
        self.action("enter", self.unit, call_id=call, identity=owner, work_key="doc")
        self.expire()
        with self.assertRaisesRegex(RunManagerError,"EXPIRED"):
            self.action("enter", self.unit, call_id=self.token(), identity=owner)
        self.assertEqual(self.claim(token=self.token())["reason"], "WORK_KEY_BUSY")
        self.action("leave", self.unit, call_id=call, identity=owner)
        self.assertTrue(self.claim(token=self.token())["granted"])
        with self.assertRaisesRegex(RunManagerError,"NOT_RENEWABLE"):
            self.action("heartbeat_agent", self.unit)

    def test_pause_denies_new_work_and_drains_previous_owner(self):
        self.claim()
        self.assertEqual(self.action("end", outcome="pause")["state"], "CLOSING")
        self.assertEqual(self.claim(token=self.token())["reason"],"TASK_RUN_NOT_OPEN")
        with self.assertRaisesRegex(RunManagerError,"NOT_RENEWABLE"):
            self.action("heartbeat_agent", self.unit)
        self.action("release_agent", self.unit)
        self.assertEqual(self.action("end", outcome="pause")["state"], "PAUSED")
        self.assertEqual(self.action("inspect")["agents"]["available"], 0)

    def test_cancel_leaves_no_agent_slot(self):
        self.claim()
        self.assertEqual(self.action("end", outcome="cancel")["state"], "CANCELLED")
        self.assertEqual(self.action("inspect")["agents"]["active"],[])


if __name__ == "__main__":
    unittest.main()
