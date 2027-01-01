"""One full test run at a time (heavy_slot.py): a second waits, a named-file run and a run inside one do not."""
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import heavy_slot

HOLD = "import heavy_slot, sys\nwith heavy_slot.slot():\n    print('in', flush=True); sys.stdin.read()"


class SlotTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = {k: v for k, v in os.environ.items() if k != heavy_slot.HELD}  # the suite this runs in may hold the real one
        env[heavy_slot.FILE] = str(Path(tmp.name) / "slot.lock")
        p = mock.patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def other(self):
        p = subprocess.Popen([sys.executable, "-c", HOLD], cwd=Path(__file__).parent, stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True)
        self.addCleanup(p.communicate)
        self.assertEqual(p.stdout.readline(), "in\n")
        return p

    def test_a_second_run_waits_then_goes_on_beside_the_first(self):
        self.other()
        err = io.StringIO()
        with heavy_slot.slot(wait=0.3, poll=0.1, err=err) as held:
            self.assertFalse(held)
        self.assertIn("waiting for it", err.getvalue())
        self.assertIn("going on beside it", err.getvalue())

    def test_a_killed_run_leaves_the_slot_free(self):
        p = self.other()
        p.kill()
        p.wait()
        with heavy_slot.slot(wait=5, poll=0.1) as held:
            self.assertTrue(held)

    def test_a_full_run_gives_way_to_the_rest_of_the_machine_and_a_small_one_does_not(self):
        for needed, more in ((True, heavy_slot.NICE), (False, 0)):
            code = ("import heavy_slot, os, subprocess, sys\nwas = os.nice(0)\nwith heavy_slot.slot({}):\n"
                    "    print(was, subprocess.check_output([sys.executable, '-c', 'import os; print(os.nice(0))'], text=True))"
                    ).format(needed)  # what it starts has it too
            was, now = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parent, capture_output=True,
                                      text=True, check=True).stdout.split()
            self.assertEqual(int(now), max(int(was), more))

    def test_a_run_started_at_the_lowest_priority_goes_on(self):  # macOS refuses os.nice(0) there
        code = ("import contextlib, heavy_slot, os\nwith contextlib.suppress(OSError):\n    os.nice(40)\n"
                "with heavy_slot.slot(wait=0) as held:\n    print('ran')")
        r = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parent, capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), "ran", r.stderr)

    def test_a_run_inside_the_holder_and_a_small_run_take_nothing(self):
        with heavy_slot.slot():
            with heavy_slot.slot(wait=0) as held:
                self.assertTrue(held)
            self.assertIn(heavy_slot.HELD, os.environ)
        self.assertNotIn(heavy_slot.HELD, os.environ)
        self.other()
        with heavy_slot.slot(needed=False, wait=0) as held:
            self.assertFalse(held)


if __name__ == "__main__":
    unittest.main()
