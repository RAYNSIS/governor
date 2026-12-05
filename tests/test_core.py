import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from raynsis_governor import core  # noqa: E402


class Lock(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patch = mock.patch.dict(os.environ, {"RAYNSIS_GOVERNOR_HOME": self.tmp.name, "RAYNSIS_GOVERNOR_MAX_LOAD": "8"})
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_only_one_holder_and_only_the_holder_releases(self):
        self.assertTrue(core.try_acquire("build"))
        self.assertFalse(core.try_acquire("encode"))
        self.assertEqual(core.holder()["label"], "build")
        self.assertFalse(core.release(pid=os.getpid() + 1))
        self.assertTrue(core.release())
        self.assertIsNone(core.holder())

    def test_lock_of_a_dead_process_is_taken_over(self):
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        core.lock_path().write_text(json.dumps({"pid": dead.pid, "label": "crashed", "since": 0}))
        self.assertIsNone(core.holder())
        self.assertTrue(core.try_acquire("next"))
        self.assertEqual(core.holder()["label"], "next")

    def test_waits_for_load_to_drop_then_acquires(self):
        loads = iter([20.0, 12.0, 3.0])
        t = [0.0]
        ok, waited, reason = core.wait_and_acquire("build", sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0], load=lambda: next(loads))
        self.assertEqual((ok, waited), (True, 2 * core.POLL_SECONDS))
        self.assertIn("above the limit", reason)

    def test_gives_up_after_max_wait_while_another_job_holds(self):
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            core.lock_path().write_text(json.dumps({"pid": other.pid, "label": "long build", "since": 0}))
            t = [0.0]
            ok, waited, reason = core.wait_and_acquire("mine", max_wait=12, sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0], load=lambda: 1.0)
            self.assertFalse(ok)
            self.assertIn("long build", reason)
        finally:
            other.kill(); other.wait()

    def test_run_passes_exit_code_releases_and_logs(self):
        with mock.patch.object(core, "current_load", return_value=1.0):
            self.assertEqual(core.main(["run", "--label", "t", "--", sys.executable, "-c", "raise SystemExit(7)"]), 7)
            self.assertIsNone(core.holder())
            self.assertEqual(core.main(["run", "--", "no-such-command-xyz"]), 127)
        events = [json.loads(l) for l in (Path(self.tmp.name) / "log.jsonl").read_text().splitlines()]
        self.assertEqual([(e["label"], e["exit"]) for e in events], [("t", 7), ("no-such-command-xyz", 127)])


if __name__ == "__main__":
    unittest.main()
