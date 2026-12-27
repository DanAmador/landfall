"""Land and explain (ticket 385): one press queues the landings and one job that waits for them. The harness is
test_hub_land_all's: a real hub, real git, a vault built by sbmap and tests/fake_worker.py for the workers and the job."""
import json
import unittest

from test_hub_runner import TEMPLATES, git
from test_hub_land_all import A, B, C, LandCase
import hub_base


def tearDownModule():
    for t in TEMPLATES.values():
        t.cleanup()
    TEMPLATES.clear()


class SweepCase(LandCase):
    def setUp(self):
        super().setUp()
        self.hold = self.root / "hold"  # while it is there, a check that passes the gate cannot run (exit 75)
        check = self.root / "check.sh"  # a file: a `;` would split it into several checks
        check.write_text("test -e {} || exit 1\ntest -e {} && exit 75\nexit 0\n".format(self.gate, self.hold))
        self.sb("mapset", "repo/one", "checks=sh {}".format(check))
        self.landing_when_job_started = []

    def launcher(self, agent, brief, repo, model, env, log, **kw):
        if env["SB_HUB_AGENT"].startswith("job:"):
            self.landing_when_job_started.append(self.state_of(A))
            self.modes[env["SB_HUB_AGENT"]] = "job"
        return super().launcher(agent, brief, repo, model, env, log, **kw)

    def jobs(self):
        with self.hub._lock:
            return [dict(i) for i in self.hub._data["queue"]["items"] if i["kind"] == "job"]


class SweepTest(SweepCase):
    def test_one_call_queues_the_landings_and_one_job_that_waits_for_them_and_a_second_is_refused(self):
        self.finished(1)
        self.hold.touch()
        got = self.hub.queue_sweep()
        self.assertEqual([q["key"] for q in got["queued"]], [A])
        [job] = self.jobs()
        self.assertEqual((job["key"], job["state"], job["after_land"], job["name"]),
                         (got["job"], "queued", [A], "land-sweep"))
        with self.assertRaisesRegex(ValueError, "already queued or running"):
            self.hub.queue_sweep()
        self.until(lambda: "could not run" in self.items()[A]["note"])  # it tries again later: its landing has not ended
        self.assertEqual(self.state_of(A), "recheck")
        for _ in range(5):
            self.sup.tick()
        [job] = self.jobs()
        self.assertEqual(job["state"], "queued")
        self.assertIn("until the landing of " + A, job["note"])
        self.assertEqual(self.landing_when_job_started, [])
        self.hold.unlink()
        self.clock.t += hub_base.RECHECK_EVERY + 1
        self.until(lambda: self.hub._ever_find(job["key"])["state"] == "done")  # with no run live it leaves the line
        [seen] = self.landing_when_job_started
        self.assertNotIn(seen, ("recheck", "checking", "landing"))
        [brief] = [l["brief"] for l in self.launched if l["key"] == job["key"]]
        self.assertIn("Write any file this job produces to this folder: ", brief)

    def test_the_prompt_names_the_failed_and_the_left_out_ticket_and_not_the_resolved_one(self):
        self.finished(1, 3)
        # A failed and nothing of it is left to land; B has a branch but a chat holds it; C is resolved
        a = self.items()[A]
        git(self.repo, "worktree", "remove", "--force", a["tree"])
        git(self.repo, "branch", "-D", a["branch"])
        self.branch(2)
        self.sb("claim", "repo/one", "002", "--by", "a chat")
        self.sb("resolve", "repo/one", "003", "--gist", "done by hand", "--answer", "done by hand")
        got = self.hub.queue_sweep()
        self.assertEqual(got["queued"], [])
        self.assertIn(C, {x["key"] for x in got["left_out"]})  # its branch is left out as resolved
        [job] = self.jobs()
        lines = {l.split()[1]: l for l in job["prompt"].splitlines() if l.startswith("- repo/one#")}
        self.assertEqual(set(lines), {A, B})
        self.assertIn("its last run failed: ", lines[A])
        self.assertIn("left out of the landing: claimed by a chat", lines[B])
        self.assertNotIn(C, job["prompt"])
        self.assertNotIn("{", job["prompt"].split("## For each ticket")[0].replace("$(cat ", ""))

    def test_nothing_stuck_queues_no_job(self):
        got = self.hub.queue_sweep()
        self.assertEqual((got["queued"], got["job"], self.jobs()), ([], None, []))


if __name__ == "__main__":
    unittest.main()
