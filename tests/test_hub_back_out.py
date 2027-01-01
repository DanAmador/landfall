"""`sbhub.py back-out`, the command the hand-review list gives to take a ticket out by hand. Until 2026-12-31 the list
gave a `git revert` of the commits of the ticket's last run: for five of that night's tickets it left the work of an
earlier landing on main and still looked done, and a merge among the commits stopped it halfway."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import HubCase, SCRIPT, free_port
from test_hub_runner import git, make_repo
import hub_undo
import sbhub  # noqa: F401

KEY = "repo/one#7"
MINE = "Ticket: repo/one/007"


class Base:
    def repo_up(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve() / "one"
        make_repo(self.repo)
        self.commit("the start", a="1\n2\n3\n", b="b\n")

    def commit(self, subject, trailer="", **files):
        for name, text in files.items():
            (self.repo / name).write_text(text)
        git(self.repo, "add", *files)
        git(self.repo, "commit", "-q", "-m", subject + ("\n\n" + trailer if trailer else ""))
        return self.head()

    def head(self):
        return git(self.repo, "rev-parse", "HEAD")

    def read(self, name):
        p = self.repo / name
        return p.read_text() if p.exists() else None

    def landed_twice(self):
        """Its first try landed, someone else's work, then its next try: as sb-workflow/linked-maps#264 did."""
        first = self.commit("feat: the page", MINE, page="one\n")
        self.commit("feat: another's", "Ticket: repo/one/008", b="b\nc\n")
        return [self.commit("fix: the page", MINE, page="one\ntwo\n", a="1\n2\n3\n4\n"), first]

    def untouched(self, why, head):
        self.assertEqual((self.head(), git(self.repo, "status", "--porcelain")), (head, ""), why)


class BackOutTest(Base, unittest.TestCase):
    def setUp(self):
        self.repo_up()

    def test_a_ticket_that_landed_twice_comes_out_whole_and_the_others_work_stays(self):
        commits = self.landed_twice()
        why, new, out = hub_undo.back_out(self.repo, KEY)
        self.assertEqual((why, new, out), (None, self.head(), commits))
        self.assertEqual((self.read("page"), self.read("a"), self.read("b")), (None, "1\n2\n3\n", "b\nc\n"))
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")
        body = git(self.repo, "log", "-1", "--format=%B")
        self.assertEqual([l for l in body.splitlines() if l.startswith("Undoes: ")], ["Undoes: " + c for c in commits])

    def test_out_once_it_is_out_and_put_back_it_can_come_out_again(self):
        commits = self.landed_twice()
        _, new, _ = hub_undo.back_out(self.repo, KEY)
        why, _, _ = hub_undo.back_out(self.repo, KEY)
        self.assertEqual(why, "nothing of repo/one#7 is left on this branch")
        self.assertEqual(hub_undo.ticket_work(self.repo, KEY, commits[0]), [])  # the commit the hub recorded is out too
        git(self.repo, "revert", "--no-edit", new)  # what the command says puts it back
        self.assertEqual(self.read("page"), "one\ntwo\n")
        self.assertEqual(hub_undo.back_out(self.repo, KEY)[0::2], (None, commits))
        self.assertIsNone(self.read("page"))

    def test_only_what_an_earlier_back_out_left_is_named(self):
        last, first = self.landed_twice()
        git(self.repo, "revert", "--no-edit", last)
        self.assertEqual(hub_undo.back_out(self.repo, KEY)[0::2], (None, [first]))
        self.assertIsNone(self.read("page"))

    def branch_merged(self, main_first, ticket_line):
        """Its branch took main in to settle a conflict, and main moved onto that merge."""
        main = git(self.repo, "branch", "--show-current")
        git(self.repo, "switch", "-q", "-c", "work")
        mine = self.commit("feat: mine", MINE, a="mine\n2\n3\n", page="one\n")
        git(self.repo, "switch", "-q", main)
        up = self.commit("feat: another's", "Ticket: repo/one/008", a="theirs\n2\n3\n", b="b\nc\n")
        git(self.repo, "switch", "-q", "work")
        subprocess.run(["git", "-C", str(self.repo), "merge", "-q", main], capture_output=True)
        (self.repo / "a").write_text("theirs and mine\n2\n3\n")
        git(self.repo, "add", "a")
        tree = git(self.repo, "write-tree")
        parents = ["-p", up, "-p", mine] if main_first else ["-p", mine, "-p", up]
        merge = git(self.repo, "commit-tree", tree, *parents, "-m", "Merge main\n\n" + ticket_line)
        git(self.repo, "reset", "-q", "--hard", merge)
        git(self.repo, "switch", "-q", main)
        git(self.repo, "merge", "-q", "--ff-only", "work")
        return [merge, mine]

    def test_a_merge_goes_with_the_work_it_brought_in_whichever_side_main_was_on(self):
        for main_first, line in ((True, "Conflict-of: repo/one/007"), (False, MINE)):
            with self.subTest(main_first=main_first):
                self.repo_up()
                commits = self.branch_merged(main_first, line)
                why, _, out = hub_undo.back_out(self.repo, KEY)
                self.assertEqual((why, out), (None, commits))
                self.assertEqual((self.read("a"), self.read("b"), self.read("page")), ("theirs\n2\n3\n", "b\nc\n", None))

    def test_a_merge_that_also_brought_in_another_tickets_work_is_refused(self):
        main = git(self.repo, "branch", "--show-current")
        git(self.repo, "switch", "-q", "-c", "work")
        self.commit("feat: another's", "Ticket: repo/one/008", b="b\nc\n")
        self.commit("feat: mine", MINE, page="one\n")
        git(self.repo, "switch", "-q", main)
        self.commit("main moves", a="0\n")
        git(self.repo, "merge", "-q", "--no-ff", "-m", "Merge work\n\n" + MINE, "work")
        head = self.head()
        why, new, _ = hub_undo.back_out(self.repo, KEY)
        self.assertEqual((why, new), ("the merge {} also brought in work that is not the ticket's".format(head[:9]), ""))
        self.untouched(why, head)

    def test_later_work_on_the_same_lines_changes_nothing_and_names_the_file(self):
        self.landed_twice()
        head = self.commit("later", page="one\nthree\n")
        why, new, out = hub_undo.back_out(self.repo, KEY)
        self.assertEqual((new, len(out)), ("", 2))
        self.assertRegex(why, r"^later work changed the same lines as [0-9a-f]{9} in page$")
        self.untouched(why, head)

    def test_an_unsaved_edit_in_its_files_is_kept_and_stops_it(self):
        self.landed_twice()
        head = self.head()
        (self.repo / "page").write_text("an edit\n")
        why, _, _ = hub_undo.back_out(self.repo, KEY)
        self.assertEqual((why, self.head(), self.read("page")), ("unsaved changes in page", head, "an edit\n"))

    def test_the_recorded_commit_is_taken_only_when_it_is_no_other_tickets(self):
        plain = self.commit("no line", page="one\n")
        theirs = self.commit("feat: another's", "Ticket: repo/one/008", b="b\nc\n")
        self.assertEqual(hub_undo.ticket_work(self.repo, KEY, plain), [plain])
        self.assertEqual(hub_undo.ticket_work(self.repo, KEY, theirs), [])
        self.assertEqual(hub_undo.ticket_work(self.repo, KEY), [])


class BackOutCommandTest(Base, HubCase):
    def setUp(self):
        super().setUp()
        self.repo_up()

    def test_it_waits_for_no_one_looks_first_and_gives_its_locks_back(self):
        commits = self.landed_twice()
        head = self.head()
        self.hub("lock", "land:one", "--by", "a landing")
        r = self.hub("back-out", KEY, "--repo", str(self.repo))
        self.assertEqual(r.returncode, 1)
        self.assertIn("nothing changed: land:one is held by a landing", r.stderr)
        r = self.hub("back-out", "repo/one#007", "--repo", str(self.repo), "--look")  # a look needs no lock
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(commits[1][:7], r.stdout)
        self.assertIn("2 commits. Nothing changed yet.", r.stdout)
        self.untouched("a look", head)
        self.hub("unlock", "land:one", "--by", "a landing")
        r = self.hub("back-out", KEY, "--repo", str(self.repo))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("repo/one#7 is out: 2 commits taken back by", r.stdout)
        self.assertIsNone(self.read("page"))
        self.assertEqual(self.get("/api/state")["locks"], {})
        self.assertEqual(self.hub("back-out", KEY, "--repo", str(self.repo)).returncode, 1)  # nothing left: never "done"

    def test_it_works_with_no_hub_running_and_refuses_a_key_or_folder_it_cannot_read(self):
        self.landed_twice()
        env = {**os.environ, "SB_HUB_PORT": str(free_port())}

        def run(*args):
            return subprocess.run([sys.executable, SCRIPT, "back-out", *args], capture_output=True, text=True, env=env).returncode
        self.assertEqual(run("seven", "--repo", str(self.repo)), 2)
        self.assertEqual(run(KEY, "--repo", str(self.repo.parent)), 2)
        self.assertEqual(run(KEY, "--repo", str(self.repo)), 0)
        self.assertIsNone(self.read("page"))


if __name__ == "__main__":
    unittest.main()
