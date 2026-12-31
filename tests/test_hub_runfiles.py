"""hub_runfiles.py: what the daily pass moves out of the vault and what stays, on a small vault with real files."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
import hub_runfiles  # noqa: E402
import hub_supervisor  # noqa: E402
import sbruns  # noqa: E402
import sbhub  # noqa: E402

RUNS = "wayfinder/proj/runs/"
OLD, NEW, BUSY = RUNS + "2026-11-01-old", RUNS + "2026-12-30-new", RUNS + "2026-11-02-busy"


class RunFilesTest(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        self.vault, self.there = tmp / "My Vault", tmp / "My Vault Runs"
        self.there.mkdir()
        self.now = time.time()
        for f in ("7.log", "7-media/plain.png", "7-media/shown.png", "7-media/linked.mp4", "7-media/named.png",
                  "7-media/by-name.jpg", "notes.json"):
            self.put("{}/{}".format(OLD, f), f)
        self.put(OLD + "/7.md", "# 7: A run\n\nIt left 7-media/plain.png and 7.log.\n\n![[7-media/shown.png]]\n")
        self.put(NEW + "/8.log", "new", days=2)
        self.put(NEW + "/9.log", "old, in a run that is still at work", days=30)
        self.put(BUSY + "/5.log", "a queued ticket's")
        self.put(RUNS + "loose.log", "in no run")
        self.put("wayfinder/proj/issues/007 a.md", "See runs/2026-11-01-old/7-media/named.png for it, and [the clip](../runs/2026-11-01-old/7-media/linked.mp4).")
        self.put("wiki/page.md", "![[by-name.jpg]]")
        self.put("wiki/logo.png", "not a run's")

    def put(self, name, text, days=20):
        f = self.vault / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
        os.utime(f, (self.now - days * 86400,) * 2)

    def plan(self):
        return {run: [f for f, _ in fs] for run, fs in hub_runfiles.plan(self.vault, self.now, {BUSY}).items()}

    def move(self):
        return hub_runfiles.move(self.vault, hub_runfiles.plan(self.vault, self.now, {BUSY}), lambda: {BUSY})

    def test_every_way_to_name_a_file_keeps_it(self):
        """The vault's own name holds a space: a ticket's whole path was cut there, and two videos were moved."""
        media, whole = OLD + "/7-media/", str(self.vault) + "/" + OLD + "/7-media/"
        ticket, run = "wayfinder/proj/issues/008 b.md", OLD + "/7.md"
        ways = {(ticket, "It is at {}a.mp4 now."): "a.mp4", (ticket, "file://{q}a.mp4"): "a.mp4",
                (ticket, "[x](obsidian://open?vault=My%20Vault&file={e}a.png)"): "a.png",
                (ticket, "see runs/2026-11-01-old/7-media/a.png"): "a.png", (ticket, "the clip two words (1).mp4 shows it"): "two words (1).mp4",
                (run, '<img src="7-media/a.png">'): "a.png", (run, "[![t](shown.png)](7-media/a.mp4)"): "a.mp4",
                (run, "![a [b] c](7-media/a.png)"): "a.png", (run, "[r]: 7-media/a.png"): "a.png",
                (run, "![](7-media/two%20words%20(1).png)"): "two words (1).png"}
        for (note, text), name in ways.items():
            with self.subTest(text):
                self.put(media + name, "x")
                self.put(note, "nothing")
                self.assertIn(media + name, self.plan()[OLD])
                self.put(note, text.format(whole, q=whole.replace(" ", "%20"), e=media.replace("/", "%2F")) if "{" in text else text)
                self.assertNotIn(media + name, self.plan().get(OLD, []))
                (self.vault / media / name).unlink()

    def test_the_hubs_own_line_about_a_tickets_log_does_not_hold_it_but_a_persons_does(self):
        log, note = OLD + "/7.log", "wayfinder/proj/issues/008 b.md"
        self.put(note, "Worker's report: {0}/{1}/7.md; its log: {0}/{1}/7.log.".format(self.vault, OLD))
        self.assertIn(log, self.plan()[OLD])
        self.put(note, "The stall shows in {}/{}/7.log near the end.".format(self.vault, OLD))
        self.assertNotIn(log, self.plan()[OLD])

    def test_a_note_written_while_the_others_are_read_counts(self):
        real, reads = hub_runfiles._used, []

        def used(*a):
            found = real(*a)
            if not reads:
                self.put("wayfinder/proj/issues/009 new.md", "Look at 7-media/plain.png.", days=0)
            reads.append(1)
            return found
        with mock.patch.object(hub_runfiles, "_used", used):
            self.assertEqual(self.plan(), {OLD: [OLD + "/7.log"]})

    def test_a_run_the_queue_took_up_since_the_plan_is_left(self):
        todo = hub_runfiles.plan(self.vault, self.now, {BUSY})
        self.assertEqual(hub_runfiles.move(self.vault, todo, lambda: {OLD}), (0, 0))

    def test_only_what_no_note_needs_of_a_quiet_run_moves(self):
        self.assertEqual(self.plan(), {OLD: [OLD + "/7-media/plain.png", OLD + "/7.log"]})

    def test_a_note_that_cannot_be_read_moves_nothing(self):
        (self.vault / "wiki" / "loop.md").symlink_to(self.vault / "wiki" / "loop.md")
        with self.assertRaises(OSError):
            self.plan()

    def test_a_ticket_that_closes_while_the_notes_are_read_is_read_at_its_new_place(self):
        real, reads = hub_runfiles._used, []
        old = self.vault / "wayfinder/proj/issues/007 a.md"

        def used(*a):
            if not reads:
                (old.parent / "done").mkdir()
                old.rename(old.parent / "done" / old.name)
            reads.append(1)
            return real(*a)
        with mock.patch.object(hub_runfiles, "_used", used):
            self.assertEqual(self.plan(), {OLD: [OLD + "/7-media/plain.png", OLD + "/7.log"]})

    def test_the_moved_run_reads_the_same_has_one_link_and_is_not_moved_twice(self):
        before = sbruns.detail(self.vault, [], "proj/old#7")
        n, size = self.move()
        self.assertEqual((n, size), (2, len("7-media/plain.png") + len("7.log")))
        self.assertTrue((self.there / OLD / "7.log").is_file())
        self.assertFalse((self.vault / OLD / "7.log").exists())
        after = sbruns.detail(self.vault, [], "proj/old#7")
        self.assertEqual({**after, "run": None}, {**before, "run": None})
        self.assertEqual(after["run"]["pictures"], before["run"]["pictures"])
        self.assertEqual(after["run"]["ended"], before["run"]["ended"])
        note = self.vault / OLD / "run-files.md"
        self.assertIn("/My%20Vault%20Runs/{}/)".format(OLD), note.read_text())
        self.assertEqual(self.plan(), {})
        self.put(OLD + "/8.log", "a later one")
        self.move()  # the note it wrote kept it quiet
        self.assertFalse((self.vault / OLD / "8.log").exists())
        self.assertEqual(note.read_text().count("file://"), 1)
        said = [json.loads(l) for l in (self.there / "moves.jsonl").read_text().splitlines()]
        self.assertEqual([(d["do"], d["file"].rsplit("/", 1)[1]) for d in said],
                         [("move", "plain.png"), ("move", "7.log"), ("link", "run-files.md"), ("move", "8.log")])

    def test_the_link_goes_at_the_end_of_the_runs_own_note_which_keeps_its_time(self):
        own = OLD + "/2026-11-01-old.md"
        self.put(own, "# The run")
        at = (self.vault / own).stat().st_mtime_ns
        self.move()
        self.assertTrue((self.vault / own).read_text().startswith("# The run\n\n## Files moved out of the vault\n\n[Logs,"))
        self.assertEqual((self.vault / own).stat().st_mtime_ns, at)
        self.assertFalse((self.vault / OLD / "run-files.md").exists())

    def test_a_file_that_changed_since_the_plan_or_is_there_already_is_left(self):
        todo = hub_runfiles.plan(self.vault, self.now, {BUSY})
        (self.vault / OLD / "7.log").write_text("it grew meanwhile")
        (self.there / OLD / "7-media").mkdir(parents=True)
        (self.there / OLD / "7-media" / "plain.png").write_text("another")
        self.assertEqual(hub_runfiles.move(self.vault, todo, set), (0, 0))
        self.assertEqual((self.there / OLD / "7-media" / "plain.png").read_text(), "another")
        self.assertFalse((self.there / "moves.jsonl").exists())

    def test_a_record_that_cannot_be_written_leaves_no_half_line_and_moves_nothing(self):
        with mock.patch("os.fsync", side_effect=OSError("the disk is full")), self.assertRaises(OSError):
            self.move()
        self.assertEqual((self.there / "moves.jsonl").read_text(), "")
        self.assertTrue((self.vault / OLD / "7.log").exists())

    def test_it_is_off_without_the_folder_and_after_an_undo(self):
        self.assertTrue(hub_runfiles.on(self.vault))
        log = self.there / "moves.jsonl"
        for last, on in (("move", True), ("link", True), ("back", False), ("unlink", False)):
            log.write_text('{"do": "back"}\n' + json.dumps({"do": last}) + "\n")
            self.assertEqual(hub_runfiles.on(self.vault), on, last)
        log.write_text('{"do": "back"}\n{"do": "mo')  # cut off by a crash: the line before it counts
        self.assertFalse(hub_runfiles.on(self.vault))
        shutil.rmtree(self.there)
        self.assertFalse(hub_runfiles.on(self.vault))

    def test_the_hub_moves_once_a_day_and_never_a_queued_tickets_run(self):
        home = self.vault.parent / "hub"
        home.mkdir()
        (home / "state.json").write_text(json.dumps({"queue": {"items": [
            {"key": "proj/busy#5", "state": "queued", "run": str(self.vault / BUSY)},
            {"key": "proj/old#7", "state": "done", "run": str(self.vault / OLD)}]}}))
        sup = object.__new__(hub_supervisor.Supervisor)
        sup.hub = mock.Mock(home=home)
        with mock.patch.dict(os.environ, {"SB_VAULT": str(self.vault)}), mock.patch("sys.stderr") as said:
            sup.move_run_files(self.now)
            self.assertFalse((self.vault / OLD / "7.log").exists(), said.write.call_args_list)
            self.assertTrue((self.vault / BUSY / "5.log").exists())
            self.put(OLD + "/8.log", "a later one")
            sup.move_run_files(self.now + hub_runfiles.EVERY - 60)
            self.assertTrue((self.vault / OLD / "8.log").exists())
            sup.move_run_files(self.now + hub_runfiles.EVERY)
            self.assertFalse((self.vault / OLD / "8.log").exists())

    def test_a_hub_that_is_not_served_never_moves_anything(self):
        """A test of the tidy step ran the real move on the real vault: it has a switch of its own, off by default."""
        sup = hub_supervisor.Supervisor(sbhub.Hub(self.vault.parent / "home", run=lambda: "[]"), port=4321)
        sup.tidy_on = sup.caches_on = True
        with mock.patch("hub_caches.clean"), mock.patch.object(sup, "move_run_files") as moves:
            sup._tidy()
        moves.assert_not_called()


if __name__ == "__main__":
    unittest.main()
