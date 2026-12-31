"""Ends that left a ticket waiting for good, or closed one whose work was gone: a fix run stopped or dropped, a job the
queue refused, a landing undone while its review ran, a hub that failed or stopped between two undone landings."""
import unittest
from unittest import mock

from test_hub_unity_stage import SupCase
import hub_git
import hub_undo


class StuckCases(SupCase):
    def held(self, **fix):
        self.hub._data["queue"]["builds"] = {str(self.repo): {
            "held": {"cmd": "make", "head": "a" * 40, "at": self.clock(), "files": ["A.cs"]}, **({"fix": fix} if fix else {})}}

    def item(self, key, state, **more):
        it = {**self.hub._item(key), "state": state, "repo": str(self.repo), **more}
        self.hub._data["queue"]["items"].append(it)
        return it

    def build(self):
        return self.hub._data["queue"]["builds"][str(self.repo)]

    def test_a_fix_run_that_ended_any_way_has_its_check_run_again(self):
        for left in ("failed", "skipped", None):
            with self.subTest(left):
                self.hub._data["queue"]["items"].clear()
                self.held(key="job:1:1", ended=False)
                if left:
                    self.item("job:1:1", left, kind="job")
                with mock.patch.object(hub_git, "_git", return_value="a" * 40), \
                        mock.patch.object(self.sup, "_off_tick") as ran:
                    self.sup._held_builds()
                self.assertEqual(ran.call_count, 1)
                self.assertTrue(self.build()["fix"]["ended"])

    def test_a_fix_run_still_going_is_waited_for(self):
        self.held(key="job:1:1", ended=False)
        self.item("job:1:1", "running", kind="job")
        with mock.patch.object(hub_git, "_git", return_value="a" * 40), mock.patch.object(self.sup, "_off_tick") as ran:
            self.sup._held_builds()
        self.assertEqual(ran.call_count, 0)
        self.assertFalse(self.build()["fix"]["ended"])

    def test_a_fix_run_the_queue_refuses_for_now_is_asked_for_again(self):
        self.held()
        with mock.patch.object(self.hub, "_queue_job", side_effect=ValueError("the night is stopping")):
            self.sup._start_fix(str(self.repo), self.build())
        self.assertNotIn("fix", self.build())
        with mock.patch.object(self.hub, "_queue_job", side_effect=ValueError("duplicate of job:1:1 (x), queued")):
            self.sup._start_fix(str(self.repo), self.build())
        self.assertEqual(self.build()["fix"], {"key": None, "ended": True})

    def test_work_undone_while_its_review_runs_is_built_again_not_closed(self):
        it = self.item("game/m#1", "review", tree=str(self.root / "t"), branch="b")
        with mock.patch.object(hub_undo, "put_back", return_value=None), mock.patch.object(hub_undo, "undone", return_value=[]):
            self.sup._backed_out({"key": "game/m#1", "repo": str(self.repo), "after": "game/m#2", "revert": "c" * 40,
                                  "errors": ["A.cs(1,1): error"], "files": ["A.cs"], "sha": "d" * 40})
        self.assertEqual(it["state"], "queued")
        with mock.patch.object(self.sup.runner, "review_end") as judged:
            self.sup._judge_reviewed({"keys": ["game/m#1"]}, False, {})
        judged.assert_not_called()

    def test_one_failed_undo_leaves_none_behind(self):
        q = self.hub._data["queue"]
        q["checking"] = {k: {"key": k, "repo": str(self.repo), "before": "a", "sha": "b"} for k in ("game/m#1", "game/m#2")}
        for k in q["checking"]:
            self.item(k, "checking")
        seen = []

        def undo(landing, why):
            seen.append((landing["key"], sorted(q.get("checking") or {})))
            if len(seen) == 1:
                raise OSError("git did not answer")
        with mock.patch.object(hub_undo, "undo_landing", undo), mock.patch.object(hub_undo, "hold_undo") as kept, \
                self.assertRaises(OSError):
            self.sup._unland()
        self.assertEqual(seen, [("game/m#1", ["game/m#1", "game/m#2"]), ("game/m#2", ["game/m#2"])])
        self.assertEqual(kept.call_count, 1)
        self.assertNotIn("checking", q)
        self.assertEqual([i["state"] for i in q["items"]], ["checking", "recheck"])

    def test_a_digest_that_was_not_written_is_not_marked_written(self):
        board = self.root / "board.md"
        it = self.item("game/m#1", "done", commit="e" * 40, title="Jump")
        self.hub._data["queue"]["runs"] = {"game/m": str(board)}
        with mock.patch("builtins.open", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.sup._digest()
        self.assertFalse(it.get("digested"))
        self.sup._digest()
        self.sup._digest()
        self.assertEqual(board.read_text().count("Jump: done"), 1)
        self.assertTrue(it["digested"])


if __name__ == "__main__":
    unittest.main()
