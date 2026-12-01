import importlib.util
import sqlite3
import subprocess
import sys
import time
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory


HELPER = Path(__file__).resolve().parents[1] / "SKILLS/education-import-orchestrator/scripts/dispatch_attempt.py"
spec = importlib.util.spec_from_file_location("dispatch_attempt", HELPER)
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)


class DispatchTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "attempts.sqlite"
        self.task = "a" * 32
        self.capture = "b" * 32
        self.snapshot = dict(task_run_id=self.task, capture_id=self.capture, state="OPEN",
                             agents=dict(limit=3, available=3))
        self.fields = dict(task=self.task, capture=self.capture, batch="doc/1-4/hash",
                           work_key="import1", managed=self.snapshot, host_active=[], host_limit=3)

    def call(self, op, **changes):
        return helper.handle(self.path, {**self.fields, **changes, "op": op})

    def test_busy_on_first_wal_switch(self):
        switches = []
        class FirstSwitchBusy(sqlite3.Connection):
            def execute(self, sql, *args):
                if sql == "PRAGMA journal_mode=WAL":
                    switches.append(sql)
                    if len(switches) == 1:
                        error = sqlite3.OperationalError("database is locked")
                        error.sqlite_errorcode = sqlite3.SQLITE_BUSY
                        raise error
                return super().execute(sql, *args)

        connect = sqlite3.connect
        with patch.object(helper.sqlite3, "connect", side_effect=lambda *a, **kw:
                          connect(*a, **kw, factory=FirstSwitchBusy)):
            with helper.journal(self.path) as db:
                self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
                self.assertEqual(db.execute("PRAGMA busy_timeout").fetchone()[0], 10000)
                token = helper.handle(db, {**self.fields, "op": "intent"})["token"]
        self.assertEqual(len(switches), 2)
        self.assertEqual(self.call("intent")["token"], token)

    def start(self):
        token = self.call("intent")["token"]
        lease = dict(id=token, state="ACTIVE", work_key="import1", expires=time.time()+300)
        self.assertEqual(self.call("launch", token=token, lease=lease)["action"], "spawn")
        return token, lease

    def test_full_host_and_eligible_replacement(self):
        self.assertEqual(self.call("intent",host_active=["/root","a","b","c"])["action"],"wait_host")
        t,l=self.start()
        self.call("started",token=t,host_ref="host-handle")
        self.call("delivered",token=t,receipt_sha256="f"*64)
        self.assertEqual(self.call("intent",batch="next",host_active=["a","b"])["action"],"wait_host")
        self.assertEqual(self.call("intent",batch="next",host_active=["a","/root/"+helper.host_name(t)])["action"],"claim")
        self.call("exit",token=t)
        self.assertEqual(self.call("intent",batch="new",host_active=["a","b"])["action"],"claim")
        self.assertEqual(self.call("intent")["action"],"sealed")

    def test_replay_and_rejection(self):
        t,l=self.start()
        self.assertEqual(self.call("launch",token=t,lease=l)["action"],"reconcile")
        with self.assertRaises(ValueError):
            self.call("retire",token=t,lease={**l,"state":"RELEASED"},reason="no response")
        self.call("retire",token=t,lease={**l,"state":"RELEASED"},spawn_rejected=True,reason="host limit")
        self.assertNotEqual(self.call("intent")["token"],t)

    def test_late_events_and_stop(self):
        t,l=self.start()
        self.call("stop")
        self.call("exit",token=t)
        self.call("started",token=t,host_ref="h")
        self.call("delivered",token=t,receipt_sha256="1"*64)
        self.call("delivered",token=t,receipt_sha256="1"*64)
        with self.assertRaises(ValueError):
            self.call("delivered",token=t,receipt_sha256="2"*64)
        self.assertEqual(self.call("intent",batch="new")["action"],"stopped")
        self.assertEqual(self.call("status")["attempts"],[])

    def test_same_token_after_process_loss(self):
        import json
        data={**self.fields,"op":"intent"}
        script = "import runpy,sys,json,os;runpy.run_path(sys.argv[1])['handle'](sys.argv[2],json.load(sys.stdin));os._exit(3)"
        result=subprocess.run([sys.executable,"-B","-c",script,str(HELPER),str(self.path)],
                              input=json.dumps(data),text=True)
        self.assertEqual(result.returncode,3)
        before=self.call("status")["attempts"][0]["token"]
        self.assertEqual(self.call("intent")["token"],before)
        self.assertEqual(self.call("intent",capture="c"*32)["action"],"reconcile")

    def test_racing_claims_and_launch(self):
        with ThreadPoolExecutor(8) as pool:
            intents=list(pool.map(lambda _:self.call("intent"),range(16)))
            tokens={i["token"] for i in intents}
            self.assertEqual(len(tokens),1)
            t=tokens.pop()
            lease=dict(id=t,state="ACTIVE",work_key="import1",expires=time.time()+300)
            actions=list(pool.map(lambda _:self.call("launch",token=t,lease=lease)["action"],range(16)))
        self.assertEqual(actions.count("spawn"),1)
        self.assertEqual(actions.count("reconcile"),15)

    def test_paused_and_expired_before_spawn(self):
        t=self.call("intent")["token"]
        lease=dict(id=t,state="ACTIVE",work_key="import1",expires=time.time()-1)
        self.assertEqual(self.call("launch",token=t,lease=lease)["action"],"inspect_lease")
        self.call("stop")
        lease["expires"]=time.time()+300
        self.assertEqual(self.call("launch",token=t,lease=lease)["action"],"stopped")
        self.call("retire",token=t,lease=None,managed={**self.snapshot,"state":"PAUSED","agent_lease":None},reason="never claimed")
        self.assertEqual(self.call("intent",batch="new")["action"],"stopped")


if __name__ == "__main__":
    unittest.main()

