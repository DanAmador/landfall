"""Fixed editor folder on another computer (hub_editors.py): initial sync, incremental updates with untracked Library
intact, setting the owner's own work there aside before it moves, and recovery from a cut-off transfer."""
import base64
import contextlib
import fcntl
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import time
import threading
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "sb" / "scripts"))
import hub_http
import hub_devices  # noqa: E402
import hub_editors  # noqa: E402
import hub_git  # noqa: E402
import hub_relay  # noqa: E402
import sbhub  # noqa: E402
import hub_cli  # noqa: E402
import hub_providers  # noqa: E402
import hub_unity  # noqa: E402
from helpers import free_port, go, SCRIPT  # noqa: E402
from test_hub_runner import REAL_VAULT  # noqa: E402
from test_hub_worktrees import FAKE_COMPILE, SK4TE_CHECKS, WorktreeCase as LandingCase  # noqa: E402

# Exact file from sk4te main, commit 98019c402f8ed0924de9177225cb1fc6e58e7f5b.
SK4TE_PROJECT = '''
# How this project works, for the sb hub (names and rules: the hub's reference/hub/project.md).
version = 1

[tool]
name  = "Unity"
lock  = "unity:sk4te"                                  # the lock tools/play and tools/compile take
reads = ["Assets/", "Packages/", "ProjectSettings/"]   # a landing outside these needs no turn

[elsewhere]                                            # the same Editor on another computer
shell         = "git-bash"
ready         = ".sb/unity/ready"
before_update = ".sb/unity/keep-scene"                 # given the folder to keep the copies in
after_update  = "tools/compile"
leave         = ["*.meta"]                             # new files Unity makes itself
stays_here    = ["saved pictures", "saved physics numbers", "replays", "frame times"]
'''.lstrip("\n")

THERE = [sys.executable, "-c", hub_relay.BOOT.split('"')[1]]  # what ssh runs over there, without ssh

# Stand-in for SSH that cuts the connection off midway through the bundle transfer.
CUTOFF_WRAPPER = """import os, subprocess, sys
child = subprocess.Popen(
    [sys.executable, "-c", {boot!r}],
    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=sys.stderr,
)
# Forward script header + script + request JSON line
hdr = sys.stdin.buffer.readline()
n = int(hdr)
child.stdin.write(hdr + sys.stdin.buffer.read(n) + sys.stdin.buffer.readline())
child.stdin.flush()
# Forward remote hello line back to caller
hello = child.stdout.readline()
sys.stdout.buffer.write(hello)
sys.stdout.buffer.flush()
# Forward bundle header, then only half of the bundle bytes, then close to simulate dropped SSH
bhdr = sys.stdin.buffer.readline()
import json
size = int(json.loads(bhdr)["bundle"])
child.stdin.write(bhdr)
half = max(1, size // 2)
if size:
    child.stdin.write(sys.stdin.buffer.read(half))
child.stdin.flush()
child.stdin.close()
child.wait()
sys.exit(255)
"""


def sh(*a, cwd=None, env=None):
    return subprocess.run(a, cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


class EditorsCase(unittest.TestCase):
    """A project here and a stand-in laptop. The tests sit in several classes: the runner runs classes side by side."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(os.path.realpath(tmp.name))
        self.home = self.root / "hub"
        self.repo = self.root / "camino"
        self.there = self.root / "laptop-home"
        self.there.mkdir()

        sh("git", "init", "-q", "-b", "main", str(self.repo))
        for k, v in (("user.name", "Owner"), ("user.email", "owner@example.com"), ("core.autocrlf", "false")):
            sh("git", "config", k, v, cwd=self.repo)

        # Simulate Windows laptop's global git config having core.autocrlf=true
        self.gitconfig = self.there / ".gitconfig"
        self.gitconfig.write_text("[core]\n\tautocrlf = true\n", encoding="utf-8")

        (self.repo / "Assets").mkdir()
        (self.repo / "Assets" / "lf.txt").write_bytes(b"line1\nline2\n")
        (self.repo / "Assets" / "crlf.txt").write_bytes(b"win1\r\nwin2\r\n")
        (self.repo / "Assets" / "scene.unity").write_text("scene v1\n", encoding="utf-8")
        (self.repo / ".gitignore").write_text("Library/\n", encoding="utf-8")
        sh("git", "add", "-A", cwd=self.repo)
        sh("git", "commit", "-qm", "v1", cwd=self.repo)
        self.c1 = sh("git", "rev-parse", "HEAD", cwd=self.repo)

        hub_devices.set_device(self.home, "laptop", "me@laptop.local")
        all_ = hub_relay.machines(self.home)
        all_["laptop"]["command"] = THERE
        hub_devices.save(self.home, all_)

        self.env_patch = mock.patch.dict(os.environ, {
            "HOME": str(self.there),
            "GIT_CONFIG_GLOBAL": str(self.gitconfig),
            "SB_HUB_HOME": str(self.home),
        })
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)

    def _commit(self, relpath, content, msg="update"):
        p = self.repo / relpath
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            p.write_bytes(content)
        else:
            p.write_text(content, encoding="utf-8")
        sh("git", "add", relpath, cwd=self.repo)
        sh("git", "commit", "-qm", msg, cwd=self.repo)
        return sh("git", "rev-parse", "HEAD", cwd=self.repo)

    def _cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = sbhub.main(["machines", *args])
        return code, out.getvalue(), err.getvalue()


class EditorsTest(EditorsCase):
    def test_syncs_asked_commit_then_newer_keeping_untracked_library_and_git_config(self):
        c2 = self._commit("Assets/scene.unity", "scene v2\n", "v2")

        # 1. Sync specifically to c1 via CLI
        code, out, err = self._cli("editor", "laptop", str(self.repo), self.c1)
        self.assertEqual(code, 0, err)
        expected_folder = (self.there / "sb-editor" / "camino").resolve()
        self.assertEqual(out.strip(), "{}  {}".format(expected_folder.as_posix(), self.c1))
        self.assertEqual(sh("git", "rev-parse", "HEAD", cwd=expected_folder), self.c1)
        self.assertEqual((expected_folder / "Assets" / "scene.unity").read_text(encoding="utf-8"), "scene v1\n")

        # core.autocrlf=input and core.longpaths=true set before first checkout (despite global autocrlf=true)
        self.assertEqual(sh("git", "config", "--local", "core.autocrlf", cwd=expected_folder), "input")
        self.assertEqual(sh("git", "config", "--local", "core.longpaths", cwd=expected_folder), "true")
        self.assertEqual((expected_folder / "Assets" / "lf.txt").read_bytes(), b"line1\nline2\n")
        self.assertEqual((expected_folder / "Assets" / "crlf.txt").read_bytes(), b"win1\r\nwin2\r\n")

        # Recorded per project in machines.json
        recorded = hub_relay.machines(self.home)["laptop"]["editors"]
        self.assertEqual(recorded[str(self.repo)], expected_folder.as_posix())

        # Untracked Unity Library files live inside the editor folder
        lib_file = expected_folder / "Library" / "Artifacts" / "cache.bin"
        lib_file.parent.mkdir(parents=True)
        lib_file.write_bytes(b"\x00\x01unity-library-cache\xff")

        # 2. Sync without commit -> defaults to main's newest (c2); Library is untouched
        code, out, err = self._cli("editor", "laptop", str(self.repo))
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "{}  {}".format(expected_folder.as_posix(), c2))
        self.assertEqual(sh("git", "rev-parse", "HEAD", cwd=expected_folder), c2)
        self.assertEqual((expected_folder / "Assets" / "scene.unity").read_text(encoding="utf-8"), "scene v2\n")
        self.assertEqual(lib_file.read_bytes(), b"\x00\x01unity-library-cache\xff")

        # 3. Repeat sync at same commit sends 0 bytes
        again = hub_editors.sync(self.home, "laptop", self.repo, c2)
        self.assertEqual(again["bytes"], 0)
        self.assertIsNone(again["patch"])

        # Temporary ref in the Mac repo was cleaned up
        self.assertEqual(sh("git", "for-each-ref", "refs/sb/editor", cwd=self.repo), "")

    def test_changed_tracked_file_is_saved_to_patch_beside_folder_before_moving_on(self):
        first = hub_editors.sync(self.home, "laptop", self.repo, self.c1)
        folder = Path(first["folder"])
        lib_file = folder / "Library" / "state.dat"
        lib_file.parent.mkdir()
        lib_file.write_text("keep-me\n", encoding="utf-8")

        # Modify a tracked file on the laptop
        (folder / "Assets" / "scene.unity").write_text("scene edited on laptop\n", encoding="utf-8")
        c2 = self._commit("Assets/scene.unity", "scene v2 from mac\n", "v2")

        code, out, err = self._cli("editor", "laptop", str(self.repo), c2)
        self.assertEqual(code, 0, err)
        self.assertIn("set aside in", err)
        self.assertIn("bring it back: git -C", err)
        self.assertEqual(sh("git", "rev-parse", "HEAD", cwd=folder), c2)
        self.assertEqual((folder / "Assets" / "scene.unity").read_text(encoding="utf-8"), "scene v2 from mac\n")
        self.assertEqual(lib_file.read_text(encoding="utf-8"), "keep-me\n")

        patches = sorted(folder.parent.glob("camino-kept-*/edits.patch"))
        self.assertEqual(len(patches), 1)
        patch_text = patches[0].read_text(encoding="utf-8")
        self.assertIn("scene edited on laptop", patch_text)
        self.assertNotIn("keep-me", patch_text)

        # Patch applies cleanly to c1
        verify_dir = self.root / "verify-patch"
        sh("git", "clone", "-q", str(self.repo), str(verify_dir))
        sh("git", "checkout", "-q", "--detach", self.c1, cwd=verify_dir)
        sh("git", "apply", "--check", str(patches[0]), cwd=verify_dir)

    def test_cutoff_midway_leaves_old_version_whole_and_next_call_finishes_it(self):
        first = hub_editors.sync(self.home, "laptop", self.repo, self.c1)
        folder = Path(first["folder"])
        lib_file = folder / "Library" / "keep.bin"
        lib_file.parent.mkdir()
        lib_file.write_bytes(b"library-data")

        # Create a commit with enough incompressible data so the bundle is substantial
        big_data = os.urandom(128 * 1024)
        c2 = self._commit("Assets/mesh.bin", big_data, "big mesh")

        wrapper = self.root / "cutoff.py"
        wrapper.write_text(CUTOFF_WRAPPER.format(boot=hub_relay.BOOT.split('"')[1]), encoding="utf-8")
        all_ = hub_relay.machines(self.home)
        all_["laptop"]["command"] = [sys.executable, str(wrapper)]
        hub_devices.save(self.home, all_)

        with self.assertRaisesRegex(RuntimeError, "editor sync to laptop failed"):
            hub_editors.sync(self.home, "laptop", self.repo, c2)

        # Old version is completely intact and no temp bundle remains
        self.assertEqual(sh("git", "rev-parse", "HEAD", cwd=folder), self.c1)
        self.assertFalse((folder / "Assets" / "mesh.bin").exists())
        self.assertEqual((folder / "Assets" / "scene.unity").read_text(encoding="utf-8"), "scene v1\n")
        self.assertEqual(lib_file.read_bytes(), b"library-data")
        self.assertEqual(list(folder.parent.glob(".sb-editor.*")), [])

        # Restore working connection: next call finishes the update cleanly
        all_["laptop"]["command"] = THERE
        hub_devices.save(self.home, all_)
        second = hub_editors.sync(self.home, "laptop", self.repo, c2)
        self.assertEqual(second["commit"], c2)
        self.assertEqual(sh("git", "rev-parse", "HEAD", cwd=folder), c2)
        self.assertEqual((folder / "Assets" / "mesh.bin").read_bytes(), big_data)
        self.assertEqual(lib_file.read_bytes(), b"library-data")

    def test_hand_update_cut_off_while_files_move_is_repaired_by_the_next_one_without_a_project_file(self):
        folder = Path(hub_editors.sync(self.home, "laptop", self.repo, self.c1)["folder"])
        for n in range(4):
            self._commit("Assets/{}.txt".format(n), "new\n")
        new = self._commit("Assets/4.txt", "new\n")
        mark = cut_while_files_move(self, folder, "Assets/2.txt",
                                    lambda: self.assertEqual(self._cli("editor", "laptop", str(self.repo))[0], 1))
        self.assertTrue((folder / "Assets" / "0.txt").exists())
        self.assertFalse((folder / "Assets" / "4.txt").exists())
        (folder / "Assets" / "scene.unity").unlink()
        code, _, err = self._cli("editor", "laptop", str(self.repo))
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(sh("git", "rev-parse", "HEAD", cwd=folder), new)
        self.assertEqual(sh("git", "status", "--porcelain", cwd=folder), "")
        self.assertFalse(mark.exists())

    def test_cutoff_on_first_sync_leaves_no_partial_folder(self):
        wrapper = self.root / "cutoff_first.py"
        wrapper.write_text(CUTOFF_WRAPPER.format(boot=hub_relay.BOOT.split('"')[1]), encoding="utf-8")
        all_ = hub_relay.machines(self.home)
        all_["laptop"]["command"] = [sys.executable, str(wrapper)]
        hub_devices.save(self.home, all_)

        with self.assertRaises(RuntimeError):
            hub_editors.sync(self.home, "laptop", self.repo, self.c1)

        expected = self.there / "sb-editor" / "camino"
        self.assertFalse(expected.exists())
        self.assertNotIn("editors", hub_relay.machines(self.home)["laptop"])

    def test_custom_folder_is_recorded_and_reused_and_invalid_inputs_fail_cleanly(self):
        custom = self.root / "custom-editor" / "game"
        res = hub_editors.sync(self.home, "laptop", self.repo, self.c1, folder=str(custom))
        self.assertEqual(res["folder"], custom.resolve().as_posix())
        self.assertEqual(hub_relay.machines(self.home)["laptop"]["editors"][str(self.repo)], custom.resolve().as_posix())

        c2 = self._commit("Assets/scene.unity", "v2\n", "v2")
        res2 = hub_editors.sync(self.home, "laptop", self.repo, c2)  # reuses recorded custom folder
        self.assertEqual(res2["folder"], custom.resolve().as_posix())
        self.assertEqual(sh("git", "rev-parse", "HEAD", cwd=custom), c2)

        for bad_args, msg in (
            (("editor", "missing", str(self.repo)), "no device named missing"),
            (("editor", "laptop", str(self.root / "not-a-repo")), "no project folder"),
            (("editor", "laptop", str(self.repo), "deadbeefdeadbeef"), "not a commit"),
        ):
            code, _, err = self._cli(*bad_args)
            self.assertEqual(code, 2)
            self.assertIn(msg, err)

    def test_switched_off_device_is_refused_before_connecting(self):
        touched = self.root / "should-not-connect"
        all_ = hub_relay.machines(self.home)
        all_["laptop"]["command"] = [sys.executable, "-c", f"open({str(touched)!r}, 'w').write('ran')"]
        hub_devices.save(self.home, all_)
        hub_devices.switch(self.home, "laptop", False)

        code, out, err = self._cli("editor", "laptop", str(self.repo), self.c1)
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("switched off", err)
        self.assertFalse(touched.exists())
        self.assertFalse((self.there / "sb-editor" / "camino").exists())
        self.assertNotIn("editors", hub_relay.machines(self.home)["laptop"])

        with self.assertRaisesRegex(ValueError, "switched off"):
            hub_editors.sync(self.home, "laptop", self.repo, self.c1)
        self.assertFalse(touched.exists())


class OwnCopyTest(EditorsCase):
    """The owner's own copy, checked out with Windows line endings."""

    def _own_copy(self):
        folder = self.root / "own" / "camino"
        sh("git", "clone", "-q", str(self.repo), str(folder))  # the global autocrlf=true applies, as on the laptop
        for k, v in (("user.name", "Owner"), ("user.email", "owner@example.com")):
            sh("git", "config", k, v, cwd=folder)
        self.assertEqual((folder / "Assets" / "lf.txt").read_bytes(), b"line1\r\nline2\r\n")
        return folder

    def _sync(self, folder, commit=None):
        return hub_editors.sync(self.home, "laptop", self.repo, commit, folder=str(folder))

    def _bring_back(self, res):
        for command in res["kept"]["back"]:
            subprocess.run(command, shell=True, check=True, capture_output=True)

    def _kept_folders(self, folder):
        return sorted(folder.parent.glob(folder.name + "-kept-*"))

    def test_windows_line_endings_are_no_edit_and_one_line_edit_is_one_line(self):
        self._commit("Assets/code.cs", "".join("line {}\n".format(i) for i in range(20)))
        folder = self._own_copy()
        code = folder / "Assets" / "code.cs"
        edited = code.read_bytes().replace(b"line 9\r\n", b"line nine\r\n")
        code.write_bytes(edited)
        # Saved again without a change, and with the other line endings: neither is an edit.
        (folder / "Assets" / "scene.unity").write_bytes(b"scene v1\r\n")
        (folder / "Assets" / "crlf.txt").write_bytes(b"win1\nwin2\n")
        (folder / "Assets" / "lf.txt").write_bytes(b"line1\nline2\n")
        self._commit("Assets/other.cs", "other\n")

        res = self._sync(folder)
        self.assertEqual(res["kept"]["edits"], ["Assets/code.cs"])
        patch = Path(res["patch"]).read_text(encoding="utf-8")
        self.assertEqual([line for line in patch.splitlines() if line[:1] in "+-" and line[:3] not in ("+++", "---")],
                         ["-line 9", "+line nine"])
        self.assertEqual(patch.count("diff --git"), 1)
        self.assertNotIn(b"line nine", code.read_bytes())
        self.assertEqual(sh("git", "status", "--porcelain", cwd=folder), "")

        self._bring_back(res)
        self.assertEqual(code.read_bytes().replace(b"\r\n", b"\n"), edited.replace(b"\r\n", b"\n"))

    def test_edit_of_a_file_kept_with_windows_line_endings_comes_back_too(self):
        folder = self._own_copy()
        (folder / "Assets" / "crlf.txt").write_bytes(b"win1\nwin2 mine\n")
        res = self._sync(folder)
        self.assertIn("-win2", Path(res["patch"]).read_text(encoding="utf-8"))
        self.assertNotIn("-win1", Path(res["patch"]).read_text(encoding="utf-8"))
        self._bring_back(res)
        self.assertEqual((folder / "Assets" / "crlf.txt").read_bytes().split(), [b"win1", b"win2", b"mine"])

    def _leave_metas(self):
        (self.repo / ".sb").mkdir()
        return self._commit(".sb/project.toml", 'version = 1\n[elsewhere]\nleave = ["*.meta"]\n')

    def test_new_files_are_set_aside_ignored_and_left_ones_stay_and_nothing_is_kept_twice(self):
        self._leave_metas()
        folder = self._own_copy()

        def leftovers():
            (folder / "Assets" / "Mine").mkdir(exist_ok=True)
            (folder / "Assets" / "Mine" / "[new] one.cs").write_text("mine\n", encoding="utf-8")
            (folder / "Assets" / "scene.unity").write_bytes(b"rewritten by the tool\r\n")

        leftovers()
        for path in ("Library/cache.bin", "Assets/Mine/[new] one.cs.meta", "Assets/lf.txt.meta"):
            (folder / path).parent.mkdir(exist_ok=True)
            (folder / path).write_text(path, encoding="utf-8")
        res = self._sync(folder)
        kept = Path(res["kept"]["folder"])
        self.assertEqual(kept.parent, folder.parent)
        self.assertRegex(kept.name, r"^camino-kept-\d{8}-\d{6}$")
        self.assertEqual(res["kept"]["new"], ["Assets/Mine/[new] one.cs"])
        self.assertEqual((kept / "new/Assets/Mine/[new] one.cs").read_text(encoding="utf-8"), "mine\n")
        self.assertTrue((kept / "new/Assets/Mine/[new] one.cs.meta").is_file())  # copied along; the one there stays
        self.assertFalse((kept / "new/Assets/lf.txt.meta").exists())
        self.assertFalse((folder / "Assets/Mine/[new] one.cs").exists())
        for path in ("Library/cache.bin", "Assets/Mine/[new] one.cs.meta", "Assets/lf.txt.meta"):
            self.assertEqual((folder / path).read_text(encoding="utf-8"), path)

        # The same leftovers the next night, while the project went on: the answer names the copy it already has.
        self._commit("Assets/other.cs", "other\n")
        leftovers()
        again = self._sync(folder)
        self.assertEqual(self._kept_folders(folder), [kept])
        self.assertIsNone(again["patch"])
        self.assertEqual(again["kept"]["again"], {p: kept.as_posix() for p in ("Assets/scene.unity", "Assets/Mine/[new] one.cs")})
        self.assertEqual(hub_editors.kept_lines(again["kept"]),
                         ["already kept in {}: Assets/scene.unity, Assets/Mine/[new] one.cs".format(kept.as_posix())])
        self.assertFalse((folder / "Assets/Mine/[new] one.cs").exists())

        # Something else beside them: only that is kept.
        leftovers()
        (folder / "Assets" / "lf.txt").write_text("an edit\n", encoding="utf-8")
        third = self._sync(folder)
        self.assertEqual((third["kept"]["edits"], third["kept"]["new"]), (["Assets/lf.txt"], []))
        self.assertIsNone(self._sync(folder)["kept"])

        self._bring_back(res)
        self.assertEqual((folder / "Assets/Mine/[new] one.cs").read_text(encoding="utf-8"), "mine\n")
        self.assertIn("rewritten by the tool", (folder / "Assets/scene.unity").read_text(encoding="utf-8"))

    def test_untracked_files_in_the_way_of_the_commit_are_set_aside(self):
        self._leave_metas()
        folder = self._own_copy()
        mine = {"Assets/new_asset.txt": "clash", "Assets/new_asset.txt.meta": "left, yet in the way", "Assets/spot": "file for a folder",
                "Library/pack/x.bin": "folder for a file"}
        for path, text in mine.items():
            (folder / path).parent.mkdir(parents=True, exist_ok=True)
            (folder / path).write_text(text, encoding="utf-8")
        (folder / "Library/keep.bin").write_text("keep", encoding="utf-8")
        (folder / "Assets/equal.txt").write_bytes(b"equal\r\n")
        for path in ("Assets/new_asset.txt", "Assets/new_asset.txt.meta", "Assets/spot/inside.txt"):
            self._commit(path, "from mac\n")
        self._commit("Assets/equal.txt", "equal\n")
        (self.repo / "Library").mkdir()
        (self.repo / "Library/pack").write_text("from mac\n", encoding="utf-8")
        sh("git", "add", "-f", "Library/pack", cwd=self.repo)
        sh("git", "commit", "-qm", "a file under an ignored folder", cwd=self.repo)

        res = self._sync(folder)
        self.assertEqual(res["kept"]["new"], sorted(mine))
        for path, text in mine.items():
            self.assertEqual((Path(res["kept"]["folder"]) / "new" / path).read_text(encoding="utf-8"), text)
        for path in ("Assets/new_asset.txt", "Assets/new_asset.txt.meta", "Assets/spot/inside.txt", "Library/pack"):
            self.assertEqual((folder / path).read_text(encoding="utf-8"), "from mac\n")
        self.assertEqual((folder / "Library/keep.bin").read_text(encoding="utf-8"), "keep")

    def test_commit_on_no_branch_stays_reachable_after_two_more_updates(self):
        folder = Path(hub_editors.sync(self.home, "laptop", self.repo, self.c1)["folder"])
        (folder / "Assets" / "lf.txt").write_text("my commit\n", encoding="utf-8")
        sh("git", "-c", "user.name=O", "-c", "user.email=o@example.com", "commit", "-qam", "mine", cwd=folder)
        mine = sh("git", "rev-parse", "HEAD", cwd=folder)
        self._commit("Assets/scene.unity", "v2\n")
        res = hub_editors.sync(self.home, "laptop", self.repo)
        self.assertRegex(res["kept"]["ref"], r"^refs/sb/kept/\d{8}-\d{6}$")
        self._commit("Assets/scene.unity", "v3\n")
        self.assertIsNone(hub_editors.sync(self.home, "laptop", self.repo)["kept"])  # the hub's own commits need no ref
        sh("git", "reflog", "expire", "--expire=now", "--all", cwd=folder)
        sh("git", "gc", "-q", "--prune=now", cwd=folder)
        self.assertEqual(sh("git", "for-each-ref", "--format=%(objectname)", "refs/sb/kept", cwd=folder), mine)
        self._bring_back(res)
        self.assertEqual((folder / "Assets" / "lf.txt").read_text(encoding="utf-8"), "my commit\n")

    def test_main_goes_along_only_forward_and_only_to_the_projects_main(self):
        folder = self._own_copy()

        def at():
            return (sh("git", "rev-parse", "HEAD", cwd=folder), sh("git", "rev-parse", "main", cwd=folder),
                    sh("git", "branch", "--show-current", cwd=folder))

        c2 = self._commit("Assets/scene.unity", "v2\n")
        self._sync(folder)
        self.assertEqual(at(), (c2, c2, "main"))
        # A ticket's commit is ahead of main, but is not the project's main.
        sh("git", "checkout", "-qb", "ticket", cwd=self.repo)
        ticket = self._commit("Assets/scene.unity", "ticket\n")
        self._sync(folder, ticket)
        self.assertEqual(at(), (ticket, c2, ""))
        sh("git", "checkout", "-q", "main", cwd=folder)
        self._sync(folder, self.c1)  # an older one
        self.assertEqual(at(), (self.c1, c2, ""))
        # The owner's own commit on main: main keeps it.
        sh("git", "checkout", "-q", "main", cwd=folder)
        sh("git", "commit", "-q", "--allow-empty", "-m", "mine", cwd=folder)
        mine = at()[0]
        sh("git", "checkout", "-q", "main", cwd=self.repo)
        c3 = self._commit("Assets/scene.unity", "v3\n")
        self.assertIsNone(self._sync(folder)["kept"])
        self.assertEqual(at(), (c3, mine, ""))

    def test_folder_in_use_is_not_moved_and_the_answer_says_why(self):
        folder = self._own_copy()
        sh("git", "checkout", "-qb", "my-idea", cwd=folder)
        (folder / "Assets" / "lf.txt").write_text("half done\n", encoding="utf-8")
        (folder / "Assets" / "new.cs").write_text("new\n", encoding="utf-8")
        before = sh("git", "status", "--porcelain", "--branch", cwd=folder)
        self._commit("Assets/scene.unity", "v2\n")

        code, out, err = self._cli("editor", "laptop", str(self.repo), "--folder", str(folder))
        self.assertEqual((code, out), (1, ""))
        self.assertIn("is in use: it is on branch my-idea; nothing there was moved", err)
        self.assertEqual(sh("git", "status", "--porcelain", "--branch", cwd=folder), before)
        self.assertEqual(sh("git", "rev-parse", "HEAD", cwd=folder), self.c1)
        self.assertEqual((folder / "Assets" / "lf.txt").read_text(encoding="utf-8"), "half done\n")
        self.assertEqual(self._kept_folders(folder), [])

        sh("git", "commit", "-qam", "half", cwd=folder)
        sh("git", "checkout", "-q", "main", cwd=folder)
        (folder / "Assets" / "lf.txt").write_text("other half\n", encoding="utf-8")
        sh("git", "commit", "-qam", "other", cwd=folder)
        subprocess.run(["git", "merge", "-q", "my-idea"], cwd=folder, capture_output=True)  # stops at a conflict
        with self.assertRaisesRegex(RuntimeError, "merge, rebase or bisect is not finished"):
            self._sync(folder)

        plain = self.root / "plain"
        plain.mkdir()
        (plain / "notes.txt").write_text("mine\n", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "no git copy"):
            self._sync(plain)
        self.assertEqual([p.name for p in plain.iterdir()], ["notes.txt"])

    def test_failure_after_setting_aside_still_names_where_it_is(self):
        folder = self._own_copy()
        (folder / "mine.txt").write_text("mine\n", encoding="utf-8")
        self._commit("Assets/scene.unity", "v2\n")
        (folder / ".git" / "index.lock").touch()  # the checkout itself fails
        with self.assertRaises(RuntimeError) as caught:
            self._sync(folder)
        kept, = self._kept_folders(folder)
        self.assertIn(kept.as_posix(), str(caught.exception))
        self.assertIn("bring it back", str(caught.exception))
        self.assertEqual((kept / "new" / "mine.txt").read_text(encoding="utf-8"), "mine\n")


class PlayTest(EditorsCase):
    def _project(self):
        for name, body in {
            ".sb/unity/ready": 'test ! -e busy',
            ".sb/unity/keep-scene": 'test "$#" -eq 1 || exit 2; mkdir -p "$1"; printf scene > "$1/saved scene.unity"',
            "tools/compile": 'test ! -e change-head || git checkout --detach HEAD^; test ! -e change-content || echo changed > Assets/lf.txt',
            "play": 'echo played; printf picture > shot.png; exit 7',
        }.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("#!/bin/sh\n" + body + "\n")
            path.chmod(0o755)
        (self.repo / ".gitignore").write_text("Library/\nbusy\nshot.png\nchange-head\nchange-content\n")
        (self.repo / ".sb/project.toml").write_text(SK4TE_PROJECT)
        sh("git", "add", "-A", cwd=self.repo)
        sh("git", "commit", "-qm", "project", cwd=self.repo)
        self.sha = sh("git", "rev-parse", "HEAD", cwd=self.repo)
        hub_providers.set_trusted(self.home, str(self.repo), True)
        self.folder = Path(hub_editors.sync(self.home, "laptop", self.repo, self.sha)["folder"])
        self.port = free_port()

    def _start_hub(self):
        server = subprocess.Popen([sys.executable, SCRIPT, "serve", "--port", str(self.port)],
                                  stdout=subprocess.PIPE, text=True, env={**os.environ, "SB_HUB_QUEUE": "0", "SB_HUB_NOTIFY": "0"})
        self.addCleanup(self._stop_hub, server)
        self.assertIn("sb hub on", server.stdout.readline())
        return server

    @staticmethod
    def _stop_hub(server):
        if server.poll() is None:
            server.kill()
            server.wait(timeout=10)
        server.stdout.close()

    def _play(self, commit=None, **kw):
        return hub_editors.run_elsewhere(self.home, "laptop", self.repo, commit or self.sha, ["play"],
                                         by="same name", pictures=["shot.png"], port=self.port, **kw)

    def _review_hold(self, *args, session="a" * 32):
        return subprocess.run([sys.executable, SCRIPT, "hold", "unity:sk4te", "--port", str(self.port),
                               "--by", "sb-hub play map", "--review", session, "--wait", "0", *args],
                              cwd=self.repo, capture_output=True, text=True)

    def test_review_prefers_laptop_and_returns_picture_and_probe(self):
        self._project()
        self._commit("play", '#!/bin/sh\ncat "$1"; printf picture > "${2:-shot.png}"\n')
        self._start_hub()
        probe = self.root / "probe.cs"
        probe.write_text("probe passed")
        for _ in range(2):
            result = self._review_hold("--picture", "shot.png", "--", "./play", str(probe))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "probe passed")
            self.assertIn("played on laptop", result.stderr)
            self.assertEqual((self.repo / "shot.png").read_bytes(), b"picture")
            self.assertEqual((self.folder / "shot.png").read_bytes(), b"picture")
        outside = self.root / "media" / "shot.png"
        result = self._review_hold("--picture", str(outside), "--", "./play", str(probe), str(outside))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(outside.read_bytes(), b"picture")
        self.assertFalse(list((self.folder / "Library").glob("sb-review-*")))
        self.assertEqual(json.loads(next((self.home / "review-editors").iterdir()).read_text())["editor"], "laptop")
        self.assertEqual(hub_cli.call(self.port, "/api/state")[1]["locks"], {})
        editors = hub_cli.call(self.port, "/api/devices")[1]["editors"]
        self.assertEqual({e["device"]: e["state"] for e in editors}, {None: "free", "laptop": "free"})
        hub_cli.call(self.port, "/api/lock", {"key": "unity:sk4te@laptop", "by": "ticket"})
        editors = hub_cli.call(self.port, "/api/devices")[1]["editors"]
        self.assertEqual(next(e for e in editors if e["device"] == "laptop")["by"], "ticket")
        hub_cli.call(self.port, "/api/unlock", {"key": "unity:sk4te@laptop", "by": "ticket"})
        # The list had the hub look at the laptop, which starts Claude in laptop-home: let it end before the folder goes.
        end = time.monotonic() + 60
        while any(d["looking"] for d in hub_cli.call(self.port, "/api/devices")[1]["devices"]) and time.monotonic() < end:
            time.sleep(.1)

    def test_review_falls_back_to_mac_and_failure_counts_only_here(self):
        self._project()
        self._commit("play", '#!/bin/sh\nif test -e remote; then echo remote-failure; exit 7; fi\necho local-success\n')
        # Ignore the remote marker so verification allows the command to run.
        sha = self._commit(".gitignore", (self.repo / ".gitignore").read_text() + "remote\n")
        hub_editors.sync(self.home, "laptop", self.repo, sha)
        self._start_hub()
        (self.folder / "remote").touch()
        result = self._review_hold("--", "./play")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "local-success\n")
        self.assertIn("playing again", result.stderr)
        self._commit("play", '#!/bin/sh\nif test -e remote; then echo remote-no-match; else echo local-success; fi\n')
        result = self._review_hold("--prints", "local-success", "--", "./play")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "local-success\n")
        self.assertIn("playing again", result.stderr)
        result = self._review_hold("--mac", "--", "./play")
        self.assertEqual(result.stdout, "local-success\n")
        self.assertNotIn("played on laptop", result.stderr)
        for index, reason in enumerate(("off", "busy", "silent", "stays")):
            hub_devices.switch(self.home, "laptop", reason != "off")
            devices = hub_relay.machines(self.home)
            devices["laptop"]["command"] = ["/usr/bin/false"] if reason == "silent" else THERE
            hub_devices.save(self.home, devices)
            key = "unity:sk4te@laptop"
            if reason == "busy":
                hub_cli.call(self.port, "/api/lock", {"key": key, "by": "ticket"})
            extra = ["--check", "saved pictures"] if reason == "stays" else []
            result = self._review_hold(*extra, "--", "./play", session=str(index) * 32)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "local-success\n")
            if reason == "busy":
                hub_cli.call(self.port, "/api/unlock", {"key": key, "by": "ticket"})
                result = self._review_hold("--", "./play", session=str(index) * 32)
                self.assertEqual(result.stdout, "local-success\n")
                self.assertNotIn("playing again", result.stderr)

    def test_remote_play_returns_output_exit_picture_and_accepts_crlf(self):
        self._project()
        self._start_hub()
        (self.folder / "Assets/lf.txt").write_bytes(b"line1\r\nline2\r\n")
        result = self._play()
        self.assertEqual(result.get("status"), "played", result)
        self.assertEqual(result["exit_code"], 7)
        self.assertEqual(result["output"], "played\n")
        self.assertEqual(base64.b64decode(result["pictures"]["shot.png"]), b"picture")
        self.assertEqual(hub_cli.call(self.port, "/api/state")[1]["locks"], {})

    def test_a_picture_never_taken_does_not_lose_the_answer(self):
        self._project()
        sha = self._commit("play", "#!/bin/sh\necho the script does not compile\nexit 1\n")
        self._start_hub()
        result = self._play(sha)
        self.assertEqual((result["status"], result.get("exit_code")), ("played", 1), result)
        self.assertEqual(result["output"], "the script does not compile\n")
        self.assertEqual(result["pictures"], {})

    def test_update_keeps_scene_and_edits_in_same_folder(self):
        self._project()
        self._start_hub()
        (self.folder / "Assets/lf.txt").write_text("owner edit\n")
        next_sha = self._commit("Assets/scene.unity", "v2\n")
        result = self._play(next_sha)
        self.assertEqual(result["status"], "played", result)
        self.assertEqual(result["exit_code"], 7)
        self.assertEqual(result["output"], "played\n")
        self.assertEqual(base64.b64decode(result["pictures"]["shot.png"]), b"picture")
        kept = result["kept"]
        place = Path(kept["folder"])
        self.assertEqual(kept["before_update"], ["saved scene.unity"])
        self.assertEqual(kept["edits"], ["Assets/lf.txt"])
        self.assertEqual((place / "saved scene.unity").read_text(), "scene")
        self.assertIn(b"owner edit", (place / "edits.patch").read_bytes())
        self.assertEqual(list(place.parent.glob("camino-kept-*")), [place])

    def test_remote_play_rejects_changed_content(self):
        self._project()
        self._start_hub()
        (self.folder / "Assets/lf.txt").write_text("different\n")
        result = self._play()
        self.assertEqual(result["status"], "not played", result)
        self.assertIn("content differs", result["reason"])
        self.assertFalse((self.folder / "shot.png").exists())

    def test_remote_play_checks_commit_after_update(self):
        self._project()
        self._start_hub()
        next_sha = self._commit("Assets/scene.unity", "v2\n")
        (self.folder / "change-head").touch()
        result = self._play(next_sha)
        self.assertEqual(result["status"], "not played", result)
        self.assertIn("another commit", result["reason"])
        self.assertFalse((self.folder / "shot.png").exists())

    def test_no_contact_when_off_or_hub_unreachable(self):
        self._project()
        with mock.patch.object(hub_editors, "_transport") as transport:
            self.assertEqual(self._play()["status"], "not played")
            self._start_hub()
            hub_devices.switch(self.home, "laptop", False)
            self.assertEqual(self._play()["status"], "not played")
            transport.assert_not_called()

    def test_same_named_holders_cannot_share_a_turn(self):
        self._project()
        self._start_hub()
        next_sha = self._commit("play", "#!/bin/sh\ntouch busy\nwhile test -e busy; do sleep .1; done\nprintf picture > shot.png\n")
        results = []
        worker = threading.Thread(target=lambda: results.append(self._play(next_sha)))
        worker.start()
        try:
            deadline = time.monotonic() + 60
            while not (self.folder / "busy").exists() and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertTrue((self.folder / "busy").exists())
            self.assertEqual(self._play(next_sha)["status"], "not played")
        finally:
            (self.folder / "busy").unlink(missing_ok=True)  # the test ends the first play: no race with a slow machine
            worker.join(timeout=60)
        self.assertEqual(results[0]["status"], "played", results)

    def test_cut_connection_keeps_lock_until_idle_after_restart(self):
        self._project()
        # The command makes the editor busy, then SSH drops before it can return a result.
        next_sha = self._commit("play", "#!/bin/sh\ntouch busy\nsleep 2\n")
        wrapper = """import os, subprocess, sys, time
child = subprocess.Popen({command!r}, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
header = sys.stdin.buffer.readline()
child.stdin.write(header + sys.stdin.buffer.read(int(header)) + sys.stdin.buffer.readline())
child.stdin.flush()
sys.stdout.buffer.write(child.stdout.readline())
sys.stdout.buffer.flush()
child.stdin.write(sys.stdin.buffer.read())
child.stdin.close()
while not os.path.exists({busy!r}):
    time.sleep(.01)
sys.exit(255)
""".format(command=THERE, busy=str(self.folder / "busy"))
        devices = hub_relay.machines(self.home)
        devices["laptop"]["command"] = [sys.executable, "-c", wrapper]
        hub_devices.save(self.home, devices)
        server = self._start_hub()
        result = self._play(next_sha, timeout=5, idle_timeout=5, sync_timeout=3, review=True)
        devices["laptop"]["command"] = THERE
        hub_devices.save(self.home, devices)
        self.assertEqual(result["status"], "not played", result)
        self.assertTrue((self.folder / "busy").exists())
        key = "unity:sk4te@laptop"
        self.assertIn(key, hub_cli.call(self.port, "/api/state")[1]["locks"])
        self.assertEqual(self._play(next_sha)["status"], "not played")
        self._stop_hub(server)
        self._start_hub()
        self.assertIn(key, hub_cli.call(self.port, "/api/state")[1]["locks"])
        (self.folder / "busy").unlink()
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if key not in hub_cli.call(self.port, "/api/state")[1]["locks"]:
                break
            time.sleep(.2)
        self.assertNotIn(key, hub_cli.call(self.port, "/api/state")[1]["locks"])


# Exact file from sk4te main (.sb/unity/keep-scene, 2026-12-28): what the game's `before_update` runs.
KEEP_SCENE = r'''#!/bin/bash
# keep-scene <folder> — before an update: every unsaved scene is saved as a copy into <folder> and
# opened again from disk, so Unity never asks about it. Exit 0 done (or nothing was unsaved),
# 75 not now or cannot tell, 1 a copy could not be written; the last line says which.
[ $# -eq 1 ] && [ -n "$1" ] || { echo "usage: keep-scene <folder>"; exit 2; }
here="$(cd "$(dirname "$0")/../../tools" && pwd)" || exit 75
mkdir -p "$1" && folder="$(cd "$1" && pwd)" || { echo "cannot make the folder $1"; exit 1; }
cd "$here/.." || exit 75

no() { echo "not now: $1"; exit 75; }

. "$here/platform.sh"
[ -n "$(sk4te_python)" ] || no "no working python (python3, python, py)"
. "$here/editor.sh"

# the Editor is a Windows program there: it wants C:/..., not Git Bash's /c/...
[ "$SK4TE_PLATFORM" = "windows" ] && folder="$(cygpath -m "$folder")"

# A method body for `script eval`. Scenes are only reopened once every copy is written.
code="$(cat <<'CS'
return Sk4te.EditorTools.Cli.OwnerSceneBackup.Keep(@"__FOLDER__");
CS
)"
quoted='""'
code="${code/__FOLDER__/${folder//\"/$quoted}}"

# MSYS2_ARG_CONV_EXCL: Git Bash must not rewrite paths inside the code
said="$(MSYS2_ARG_CONV_EXCL='*' ask 'r' script eval --code "$code")" || no "Unity does not answer"
case "$said" in
  "ok: "*)   echo "${said#ok: }" ;;
  "wait: "*) no "${said#wait: }" ;;
  "no: "*)   echo "${said#no: }"; exit 1 ;;
  *)         no "Unity answered something else: $said" ;;
esac
'''

# `ask` as in the game's tools/editor.sh, and the two things keep-scene takes from tools/platform.sh.
EDITOR_SH = r'''ask() {
  local expr="$1"; shift
  unity command --json "$@" 2>/dev/null | "$PY" -c '
import json, sys
try:
    r = json.load(sys.stdin)
except Exception:
    sys.exit(1)
if isinstance(r, dict) and r.get("success") is False and "errors" in r and "data" in r:
    sys.exit(1)
print(eval(sys.argv[1]))
' "$expr"
}
'''
PLATFORM_SH = "SK4TE_PLATFORM=macos\nPY=python3\nsk4te_python() { echo python3; }\n"

# Stands in for the `unity` program: the answers of the game's OwnerSceneBackup.Keep, as `unity command --json` prints
# them. An unsaved scene is the file `unsaved` in the copy; `in-play` there says Unity plays.
UNITY = r'''#!{python}
import json, os, re, subprocess, sys
head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
folder = re.search(r'OwnerSceneBackup\.Keep\(@"(.*?)"\)', sys.argv[-1]).group(1)
if os.path.exists("in-play"):
    said = "wait: Unity is in Play"
elif os.path.exists("unsaved"):
    os.makedirs(folder + "/1f0c")
    os.rename("unsaved", folder + "/1f0c/Bay.unity")  # opened again from disk: no longer unsaved
    said = "ok: kept 1 scene(s) in " + folder
else:
    said = "ok: no unsaved scene"
with open(os.environ["UNITY_LOG"], "a") as f:
    f.write(json.dumps([head, said]) + "\n")
print(json.dumps(said))
'''

# Stands in for the game's tools/compile: notes the version, and prints a compiler's error as that prints it.
COMPILE = """#!/bin/sh
git rev-parse HEAD >> "$COMPILE_LOG"
test ! -e hold || sleep 60
if grep -rq broken one 2>/dev/null; then
  echo "❌ compile errors (failed, 12 s):"
  echo "    one/a.cs(3,1): error CS1002: ; expected"
  exit 1
fi
echo "✅ clean"
"""

# Stands in for SSH: when `file` is there the connection drops and everything it started over there dies with it.
DROPS_AT = """import os, shutil, signal, subprocess, sys, time
p = subprocess.Popen({command!r}, start_new_session=True)
while p.poll() is None:
    if os.path.exists({file!r}):
        os.killpg(p.pid, signal.SIGKILL)
        shutil.copy({record!r}, {record!r} + ".then")
        sys.exit(255)
    time.sleep(.01)
sys.exit(p.returncode)
"""


def serve(case):
    server = sbhub.HubServer(("127.0.0.1", 0), sbhub.make_handler(case.hub))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    case.addCleanup(server.server_close)
    case.addCleanup(server.shutdown)
    return server.server_address[1]


def cut_while_files_move(case, folder, path, run):
    """`run` an update whose connection drops for good while Git over there writes `path`; its mark, a minute old."""
    reached, attributes = case.root / "reached", folder / ".git" / "info" / "attributes"
    attributes.parent.mkdir(exist_ok=True)
    attributes.write_text(path + " filter=slow\n")
    sh("git", "config", "filter.slow.smudge", "touch '{}'; sleep 60".format(reached), cwd=folder)
    record = case.home / "editor-copies.json"
    if not record.exists():
        record.write_text("{}")
    devices = hub_relay.machines(case.home)
    devices["laptop"]["command"] = [sys.executable, "-c", DROPS_AT.format(command=THERE, file=str(reached), record=str(record))]
    hub_devices.save(case.home, devices)
    run()
    case.assertTrue(reached.exists())
    attributes.unlink()
    reached.unlink()
    devices = hub_relay.machines(case.home)
    devices["laptop"]["command"] = THERE
    hub_devices.save(case.home, devices)
    # A minute goes by over there: Git's own lock, left by the cut, is no longer fresh.
    mark, lock = Path(str(folder) + ".sb-editor-unusable"), folder / ".git" / "index.lock"
    said = json.loads(mark.read_text())
    case.assertEqual(said["phase"], "moving")
    mark.write_text(json.dumps({**said, "at": said["at"] - 60}))
    os.utime(lock, (lock.stat().st_mtime - 60,) * 2)
    return mark


class FollowTest(LandingCase):
    """The laptop's copy follows main by itself: real landings through the hub's tick (its clock is moved by hand), the
    real remote program on a folder here, the game's project file and its own keep-scene."""

    def setUp(self):
        super().setUp()
        self.home = self.hub.home
        self.compiled, self.asked = self.root / "compiled", self.root / "asked"
        env = mock.patch.dict(os.environ, COMPILE_LOG=str(self.compiled), UNITY_LOG=str(self.asked), AFTER=str(self.root / "after"))
        env.start()
        self.addCleanup(env.stop)
        (self.root / "bin" / "unity").write_text(UNITY.replace("{python}", sys.executable))
        (self.root / "bin" / "unity").chmod(0o755)
        for name, body in {
            ".sb/unity/ready": "#!/bin/sh\ntest ! -e busy\n", ".sb/unity/keep-scene": KEEP_SCENE,
            "tools/editor.sh": EDITOR_SH, "tools/platform.sh": PLATFORM_SH, "tools/compile": COMPILE,
            "play": "#!/bin/sh\necho played >> \"$COMPILE_LOG\"\ncat README.md\n",
            # the landing's own check on the Mac: `$AFTER.wait` there holds it, `$AFTER.fail` fails it
            ".sb/after.sh": 'touch "$AFTER.began"\nwhile [ -e "$AFTER.wait" ]; do sleep .05; done\ntest ! -e "$AFTER.fail"\n',
            ".sb/checks": "after-landing: sh .sb/after.sh\n",
            ".gitignore": "Library/\nbusy\nhold\nunsaved\nin-play\n",
            ".sb/project.toml": SK4TE_PROJECT,
        }.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body)
            path.chmod(0o755)
        sh("git", "add", "-A", cwd=self.repo)
        sh("git", "commit", "-qm", "project", cwd=self.repo)
        self.sb("mapset", "repo/one", "checks=")
        hub_providers.set_trusted(self.home, str(self.repo), True)
        hub_devices.set_device(self.home, "laptop", "me@laptop.local")
        self.reach(THERE)
        self.folder = Path(hub_editors.sync(self.home, "laptop", self.repo)["folder"])
        (self.folder / "Library").mkdir()

    def reach(self, command):
        devices = hub_relay.machines(self.home)
        devices["laptop"]["command"] = command
        hub_devices.save(self.home, devices)

    def main(self):
        return sh("git", "rev-parse", "refs/heads/main", cwd=self.repo)

    def commit(self, name, text):
        path = self.repo / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)
        sh("git", "add", name, cwd=self.repo)
        sh("git", "commit", "-qm", "by hand", cwd=self.repo)
        return self.main()

    def at(self):
        return sh("git", "rev-parse", "HEAD", cwd=self.folder)

    def builds(self):
        return self.compiled.read_text().split() if self.compiled.exists() else []

    def row(self):
        """The copy as GET /api/devices answers it."""
        [device] = self.hub.devices()["devices"]
        [copy] = device["copies"]
        return copy

    def ticks(self, seconds=hub_editors.Copies.QUIET + 1):
        """The hub's tick sees main as it is, then again `seconds` later; the copy that starts, if any, ends."""
        self.sup.tick()
        self.clock.t += seconds
        self.sup.tick()
        self.settle()

    def settle(self):
        for t in list(self.sup.copies.threads.values()):
            t.join(timeout=60)
            self.assertFalse(t.is_alive())

    def copied(self):
        self.ticks()
        self.assertEqual((self.at(), self.row()["commit"], self.row()["usable"], self.row()["why"]),
                         (self.main(), self.main(), True, None))

    def play(self, commit=None, **kw):
        return hub_editors.run_elsewhere(self.home, "laptop", self.repo, commit or self.main(), ["play"], by="a ticket",
                                         port=self.serve(), **kw)

    def serve(self):
        """This hub's own HTTP door, which a play knocks on from outside the hub."""
        return serve(self)

    def restart(self):
        self.sup.stop()
        self.hub.flush()
        self.hub = sbhub.Hub(self.home, now=self.clock, launcher=self.launcher)
        self.sup = sbhub.Supervisor(self.hub, port=4321)
        self.sup.probe, self.sup.close_off = self.probe, False
        self.addCleanup(self.sup.stop)

    def waited(self, line):
        """Whether a play holds its place in the line for the editor there."""
        with open(line, "a+b") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
        return False

    def test_three_quick_landings_make_one_copy_compiled_there(self):
        self.copied()
        self.assertEqual(self.builds(), [self.main()])
        self.tick_all()
        self.spread()
        go(self.hub)
        self.until(lambda: all(self.state_of("repo/one#{}".format(n)) == "done" for n in (1, 2, 3)))
        self.assertEqual(len(self.builds()), 1)  # none started while they landed
        self.copied()
        self.assertEqual(self.builds()[1:], [self.main()])  # one copy, one compile, of the last
        for f in ("one/done.txt", "two/done.txt", "one/sub/done.txt"):
            self.assertTrue((self.folder / f).exists(), f)
        self.assertEqual(self.hub.state()["locks"], {})
        self.assertGreater(self.row()["at"], 0)
        self.ticks(3600)
        self.assertEqual(len(self.builds()), 2)  # nothing new on main: nothing to do

    def test_a_landing_still_checked_or_taken_back_is_never_sent(self):
        self.copied()
        before, sent = self.main(), []
        real = hub_editors._transport

        def spy(machine, repo, commit, *a, **kw):
            sent.append(commit)
            return real(machine, repo, commit, *a, **kw)
        Path(os.environ["AFTER"] + ".wait").touch()
        Path(os.environ["AFTER"] + ".fail").touch()
        self.sup.check_async = True  # as the served hub: the tick goes on while a landing is checked
        with mock.patch.object(hub_editors, "_transport", spy):
            self.only(1)
            self.until(lambda: Path(os.environ["AFTER"] + ".began").exists())
            landed = self.main()
            self.assertNotEqual(landed, before)  # it is on main, and its check runs
            self.assertEqual(hub_editors.finished(self.hub, str(self.repo)), before)
            self.ticks()
            self.ticks()
            self.assertNotEqual(self.hub.active_landings(), [])  # it was under way all along
            self.assertEqual((sent, self.at()), ([], before))
            Path(os.environ["AFTER"] + ".wait").unlink()
            self.until(lambda: self.state_of("repo/one#1") == "failed" and not self.hub.active_landings())
            self.assertFalse((self.repo / "one" / "done.txt").exists())  # taken back, by a commit on top
            self.assertNotEqual(self.main(), before)
            self.ticks()
            self.ticks()
        self.assertEqual((sent, self.at()), ([], before))

    def test_a_copy_cut_off_halfway_is_unusable_until_the_next_hub_repairs_it(self):
        self.copied()
        for n in range(5):
            self.commit("one/{}.txt".format(n), "new\n")
        new = self.commit("one/3.txt", "newer\n")
        # Git over there stops at the fourth of five files, long enough for the connection to drop.
        mark, lock = cut_while_files_move(self, self.folder, "one/3.txt", self.ticks), self.folder / ".git" / "index.lock"
        self.assertTrue((self.folder / "one" / "0.txt").exists())
        self.assertFalse((self.folder / "one" / "4.txt").exists())
        self.assertNotEqual(self.at(), new)
        self.assertEqual((self.row()["usable"], self.row()["copying"]), (False, None))
        self.assertIn("connection", self.row()["why"])
        missing = self.folder / "README.md"
        missing.unlink()  # a file in the index that mend would restore
        (self.folder / "busy").touch()
        hub_editors.recover_elsewhere(self.home, self.hub.unlock)
        self.assertTrue(lock.exists())
        self.assertFalse(missing.exists())
        (self.folder / "busy").unlink()
        hub_editors.recover_elsewhere(self.home, self.hub.unlock)  # Unity is idle: the turn is free again
        for commit in (new, self.at()):  # neither the version it was on its way to nor the one it still names
            said = self.play(commit)
            self.assertEqual(said["status"], "not played", said)
            self.assertIn("unusable", said["reason"])
        self.assertNotIn("played", self.builds())
        self.assertTrue(lock.exists())
        self.assertFalse(missing.exists())

        # The hub ended in that same moment: its record still says the copy is on its way.
        os.replace(str(self.home / "editor-copies.json.then"), str(self.home / "editor-copies.json"))
        self.restart()
        self.assertEqual(self.row()["copying"], new)
        (self.folder / "busy").touch()
        self.ticks()
        self.assertTrue(lock.exists())
        self.assertFalse(missing.exists())
        (self.folder / "busy").unlink()
        self.clock.t += self.sup.copies.AGAIN
        self.copied()
        self.assertEqual(sh("git", "status", "--porcelain", cwd=self.folder), "")
        self.assertFalse(mark.exists())
        self.assertEqual(self.row()["kept"], [])  # its own half-written files are not taken for the owner's
        self.assertEqual(self.play(new)["status"], "played")

    def test_a_copy_cut_off_halfway_is_repaired_by_hand_only_once_the_editor_is_idle(self):
        self.copied()
        for n in range(4):
            self.commit("one/{}.txt".format(n), "new\n")
        new = self.commit("one/4.txt", "new\n")
        mark = cut_while_files_move(self, self.folder, "one/2.txt", self.ticks)
        missing, by_hand = self.folder / "README.md", ("editor", "laptop", str(self.repo))
        missing.unlink()
        home = mock.patch.dict(os.environ, SB_HUB_HOME=str(self.home))
        home.start()
        self.addCleanup(home.stop)

        def refused(why):
            code, out, err = EditorsCase._cli(self, *by_hand)
            self.assertEqual((code, out), (1, ""))
            self.assertIn(why, err)
            self.assertFalse(missing.exists())
            self.assertEqual(json.loads(mark.read_text())["phase"], "moving")
        (self.folder / "busy").touch()
        refused("editor not ready")
        (self.folder / "busy").unlink()
        hub_providers.set_trusted(self.home, str(self.repo), False)
        refused("trust the project")
        hub_providers.set_trusted(self.home, str(self.repo), True)
        self.assertEqual(EditorsCase._cli(self, *by_hand)[0], 0)
        self.assertEqual((self.at(), missing.exists()), (new, True))
        self.assertEqual(sh("git", "status", "--porcelain", cwd=self.folder), "")
        self.assertTrue(mark.exists())  # not compiled yet: still no plays there
        self.copied_after(self.sup.copies.AGAIN)
        self.assertEqual(self.builds()[-1], new)
        self.assertFalse(mark.exists())

    def test_a_copy_that_may_not_begin_says_why_until_it_can(self):
        self.copied()
        old, new = self.at(), self.commit("one/a.txt", "new\n")
        hub_providers.set_trusted(self.home, str(self.repo), False)
        self.ticks()
        self.assertEqual((self.at(), self.row()["usable"], self.row()["why"]), (old, True, "project is not trusted"))
        hub_providers.set_trusted(self.home, str(self.repo), True)
        self.copied_after(self.sup.copies.AGAIN)
        self.assertEqual(self.at(), new)

    def test_a_copy_over_its_time_limit_is_unusable_and_tried_again(self):
        self.copied()
        new = self.commit("one/a.txt", "new\n")
        (self.folder / "hold").touch()
        # The limit holds for the idle check and keep-scene too: on a busy Mac one second stopped those, before anything moved.
        with mock.patch.object(hub_editors.Copies, "COMMAND", 10):
            self.ticks()
        self.assertFalse(self.row()["usable"], self.row())
        self.assertIn("tools/compile took longer than 10 s", self.row()["why"])
        self.assertEqual(self.play(new)["status"], "not played")  # what was stopped may still run: the turn stays taken
        hub_editors.recover_elsewhere(self.home, self.hub.unlock)
        self.assertIn("unusable", self.play(new)["reason"])
        (self.folder / "hold").unlink()
        self.sup.tick()
        self.settle()
        self.assertFalse(self.row()["usable"])  # not at once again
        self.copied_after(self.sup.copies.AGAIN)

    def copied_after(self, seconds):
        hub_editors.recover_elsewhere(self.home, self.hub.unlock)
        self.ticks(seconds + 1)
        self.assertEqual((self.at(), self.row()["usable"], self.row()["why"]), (self.main(), True, None))

    def test_an_unsaved_scene_is_kept_beside_the_copy_before_it_moves(self):
        self.copied()
        old = self.at()
        (self.folder / "unsaved").write_text("half a ramp\n")
        (self.folder / "in-play").touch()
        self.asked.unlink()
        new = self.commit("one/a.txt", "new\n")
        self.ticks()
        self.assertEqual(self.at(), old)  # Unity plays: nothing moves, and the scene is still open there
        self.assertIn("Unity is in Play", self.row()["why"])
        self.assertTrue(self.row()["usable"])
        (self.folder / "in-play").unlink()
        self.copied_after(self.sup.copies.AGAIN)
        [folder] = self.folder.parent.glob("repoA-kept-*")
        self.assertEqual((folder / "1f0c" / "Bay.unity").read_text(), "half a ramp\n")
        self.assertEqual([json.loads(x) for x in self.asked.read_text().splitlines()],
                         [[old, "wait: Unity is in Play"], [old, "ok: kept 1 scene(s) in {}".format(folder)]])
        self.assertIn("1f0c/Bay.unity", " ".join(self.row()["kept"]))
        self.assertEqual(self.builds()[-1], new)
        self.commit("one/b.txt", "new\n")
        self.copied()
        self.assertEqual(json.loads(self.asked.read_text().splitlines()[-1])[1], "ok: no unsaved scene")
        self.assertEqual(list(self.folder.parent.glob("repoA-kept-*")), [folder])  # no empty folder is left

    def test_stage_turn_keeps_copy_at_landed_commit_and_follows_main_after(self):
        self.copied()
        before = self.main()
        landed = self.commit("one/landed.txt", "landed\n")
        landing = {"key": "repo/one#9", "repo": str(self.repo), "before": before, "sha": landed, "tree": "", "branch": ""}
        by = hub_git._landing_by(landing)
        self.assertTrue(self.hub.lock("unity:repoA", by, landing=landing)["ok"])
        self.assertEqual(hub_editors.finished(self.hub, str(self.repo)), before)
        got = hub_editors.take_stage(self.home, "laptop", self.repo, landed, by=by, hub=self.hub)
        self.assertEqual(got["commit"], landed)
        self.assertEqual(self.at(), landed)
        # While the stage holds its turn on the laptop, Copies must not move it back to `before`.
        self.ticks()
        self.ticks(self.sup.copies.AGAIN + 1)
        self.assertEqual(self.at(), landed)
        # Once the stage ends and releases its locks, Copies moves the laptop to main's newest finished commit.
        hub_editors.release_stage(self.home, "laptop", self.repo, by=by, hub=self.hub)
        self.hub.unlock("unity:repoA", by)
        newest = self.commit("one/after.txt", "after\n")
        self.copied()
        self.assertEqual(self.at(), newest)

    def test_hand_linked_copy_whose_before_update_fails_stays_unusable_until_after_update_passes(self):
        # Link a copy at main's commit by hand (no after_update has run yet).
        commit = self.main()
        hub_editors.sync(self.home, "laptop", self.repo, commit, str(self.folder))
        self.assertEqual(self.at(), commit)
        self.assertEqual(self.builds(), [])
        (self.folder / "in-play").touch()  # makes before_update fail
        self.ticks()
        self.assertFalse(self.row()["usable"], self.row())
        self.assertIn("Unity is in Play", self.row()["why"])
        self.assertEqual(self.builds(), [])
        # Once before_update can succeed, Copies retries and marks it usable only after after_update goes through.
        (self.folder / "in-play").unlink()
        self.copied_after(self.sup.copies.AGAIN)
        self.assertEqual(self.builds(), [commit])

    def test_a_compile_error_is_kept_with_its_version_and_the_next_landing_clears_it(self):
        self.copied()
        broken = self.commit("one/a.cs", "broken\n")
        self.ticks()
        self.ticks(3600)
        row = self.row()
        self.assertEqual((row["commit"], row["usable"], row["errors"]),
                         (broken, False, ["one/a.cs(3,1): error CS1002: ; expected"]))
        self.assertEqual(self.builds().count(broken), 1)  # the same version is not built twice
        self.assertEqual(self.hub.state()["locks"], {})
        self.assertIn("CS1002", self.play(broken)["reason"])
        self.commit("one/a.cs", "fine\n")
        self.copied()
        self.assertEqual(self.row()["errors"], [])

    def test_a_computer_switched_on_is_brought_up_to_date_and_one_switched_off_is_left_alone(self):
        self.copied()
        hub_devices.switch(self.home, "laptop", False)
        self.commit("one/a.txt", "new\n")
        with mock.patch.object(hub_editors, "_transport") as transport:
            self.ticks(3600)
            transport.assert_not_called()
        hub_devices.switch(self.home, "laptop", True)
        self.copied()
        builds = len(self.builds())
        hub_devices.switch(self.home, "laptop", False)
        self.ticks()
        hub_devices.switch(self.home, "laptop", True)
        self.copied()
        self.assertEqual(len(self.builds()), builds)  # clean, already compiled at main
        # Main did not change while it was off, but the owner did there: it is looked at, whatever the record says.
        hub_devices.switch(self.home, "laptop", False)
        self.ticks()
        (self.folder / "README.md").write_text("mine\n")
        hub_devices.switch(self.home, "laptop", True)
        self.copied()
        self.assertEqual((self.folder / "README.md").read_text(), "x\n")
        self.assertIn("README.md", self.row()["kept"][0])
        self.assertEqual(len(self.builds()), builds + 1)

    def test_copy_and_play_record_the_version_before_releasing_the_turn(self):
        self.copied()
        old = self.main()
        new = self.commit("one/a.txt", "new\n")
        recorded = []
        unlock = self.hub.unlock

        def observe(key, by):
            recorded.append((self.at(), self.row()["commit"], self.row()["copying"], self.row()["usable"]))
            return unlock(key, by)

        with mock.patch.object(self.hub, "unlock", side_effect=observe):
            self.copied()
            self.assertEqual(self.play(old)["status"], "played")
            self.copied()
        self.assertEqual(recorded, [(new, new, None, True), (old, old, None, True), (new, new, None, True)])

    def test_a_ticket_waiting_to_play_there_goes_before_a_copy(self):
        self.copied()
        new = self.commit("one/a.txt", "new\n")
        key = "unity:sk4te@laptop"
        self.assertTrue(self.hub.lock(key, "somebody")["ok"])
        old, played = self.at(), []
        waits = threading.Thread(target=lambda: played.append(self.play(old, wait=120)))
        waits.start()
        try:
            line = hub_editors._reservation(self.home, key).with_suffix(".wait")
            end = time.monotonic() + 60
            while time.monotonic() < end and not self.waited(line):
                time.sleep(.02)
            review = self.play(old, review=True)
            self.assertEqual(review, {"status": "not played", "reason": "a ticket waits to play there"})
            with mock.patch.object(hub_editors, "_take", wraps=hub_editors._take) as take:
                self.ticks()  # due, but somebody has the editor and a ticket waits
                self.assertTrue(any(c.args[4] for c in take.call_args_list))
            self.assertEqual(self.row()["why"], None)  # giving way is nothing to report
            self.hub.unlock(key, "somebody")
        finally:
            waits.join(timeout=180)
        self.assertEqual(played[0]["status"], "played", played)
        self.assertNotIn(new, self.builds())  # the play came first
        self.copied_after(self.sup.copies.TAKEN)
        self.assertEqual(self.builds()[-2:], ["played", new])


# Stands in for the game's tools/play: notes the version, then runs `--code` with sh. Exit 1 when that fails, as there.
TOOLS_PLAY = """#!/bin/sh
echo "$(git rev-parse HEAD) $2" >> "$PLAY_LOG"
sh -c "$2" || exit 1
"""
LANDS = 'echo "PASS: lands at 0.31 s"'
# works on main and once the writer came back to it; its first try breaks it
BREAKS = 'n=$(cat one/done.txt 2>/dev/null | wc -l); if [ $n -eq 1 ]; then echo "too low: 0.12 m"; exit 1; fi; echo "PASS: jumps 1.20 m"'
NEVER = 'echo "no gamepad here"; exit 1'


def check(n, title, code, prints="PASS:"):
    """A Play check as the worker's brief asks for it."""
    return "\n".join(["{}. {}".format(n, title), "- **Command**: `tools/play --code '{}'`".format(code),
                      "- **Probe**: inline; it compiled", "- **Expect**: within 5 %",
                      *(["- **Prints**: `{}`".format(prints)] if prints else []), "- **Minutes**: 1"])


class FirstThereTest(LandingCase):
    """A finished game ticket plays on the laptop before its turn on the Mac (ticket 363): real tries and landings through
    the hub's tick, the real remote program on a folder here, the game's project file."""

    def setUp(self):
        super().setUp()
        self.home = self.hub.home
        self.plays, self.stages = self.root / "plays", self.root / "integrate.jsonl"
        env = mock.patch.dict(os.environ, PLAY_LOG=str(self.plays), FAKE_INTEGRATE_CALLS=str(self.stages),
                              FAKE_COMPILE_LOG=str(self.root / "compile.jsonl"),
                              FAKE_COMPILE_STATE=str(self.root / "hub" / "state.json"))
        env.start()
        self.addCleanup(env.stop)
        self.sb("mapset", "repo/one", "checks=")
        for name, body in {
            ".sb/checks": SK4TE_CHECKS, ".sb/checks-compile.py": FAKE_COMPILE, ".sb/project.toml": SK4TE_PROJECT,
            "ProjectSettings/ProjectVersion.txt": "m_EditorVersion: 6000.5.5f1\n",
            ".sb/unity/ready": "#!/bin/sh\ntest ! -e busy\n", ".sb/unity/keep-scene": "#!/bin/sh\n",
            "tools/compile": "#!/bin/sh\n", "tools/play": TOOLS_PLAY, ".gitignore": "Library/\nbusy\n",
            "one/level.txt": "".join("line {}\n".format(n) for n in range(20)),
        }.items():
            self.write(name, body)
        self.start = self.save("a game")
        hub_providers.set_trusted(self.home, str(self.repo), True)
        hub_devices.set_device(self.home, "laptop", "me@laptop.local")
        self.reach(THERE)
        self.folder = Path(hub_editors.sync(self.home, "laptop", self.repo)["folder"])
        self.sup.runner.port = serve(self)
        self.asked, lock = [], self.hub.lock  # (lock, how much the laptop had played by then)

        def spy(key, *a, **kw):
            self.asked.append((key, len(self.played())))
            return lock(key, *a, **kw)
        self.hub.lock = spy
        patcher = mock.patch.multiple(sbhub, LAND_LOCK_POLL=0.05, LAND_LOCK_WAIT=0.2, UNITY_POLL=0)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.mac = "unity:" + self.repo.name
        self.really = sbhub.UnityKind._hub_plays
        alone = mock.patch.object(sbhub.UnityKind, "_hub_plays", return_value=False)  # these are about what an agent is handed
        self.hub_plays = alone.start()
        self.addCleanup(alone.stop)

    def write(self, name, body):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
        path.chmod(0o755)

    def save(self, words):
        sh("git", "add", "-A", cwd=self.repo)
        sh("git", "commit", "-qm", words, cwd=self.repo)
        return sh("git", "rev-parse", "HEAD", cwd=self.repo)

    def reach(self, command):
        devices = hub_relay.machines(self.home)
        devices["laptop"]["command"] = command
        hub_devices.save(self.home, devices)

    def report(self, *checks):
        self.sup.kinds.get(sbhub.UnityKind).unity_cmd = lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 0, '{"status": "ready"}', "")
        os.environ["FAKE_REPORT"] = "## In plain words\n\nIt jumps.\n\n## Play checks\n\n{}\n\n## Files\n\nnone\n".format("\n\n".join(checks))

    def main_moves(self, name, body):
        """Main gains this while the ticket's worker runs."""
        launch, moved = self.hub.launcher, []

        def launcher(*a, **kw):
            if not moved:
                self.write(name, body)
                moved.append(self.save("another ticket"))
            return launch(*a, **kw)
        self.hub.launcher = launcher

    def played(self):
        """[commit, code] of everything the laptop played."""
        return [l.split(" ", 1) for l in self.plays.read_text().splitlines()] if self.plays.exists() else []

    def lands(self):
        """Ticket 1 done: its item and the Play checks its one turn on the Mac was handed."""
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "done")
        return self.items()["repo/one#1"], self.handed()

    def handed(self):
        [brief] = [l["brief"] for l in self.launched if l["brief"].startswith("# Bring ")]
        return brief.split("### The worker's Play checks, to run as they are\n\n")[1].split("\n\n### Changed files")[0]

    def mac_plays_all(self, *checks):
        _, handed = self.lands()
        self.assertEqual(handed, "\n\n".join(checks))

    def test_with_all_its_checks_passed_there_the_mac_only_compiles_and_no_agent_runs(self):
        real = type(self.sup.kinds.get(sbhub.UnityKind))
        self.sb("set", "repo/one", "001", "done_when=1. In Play: it jumps.", "--no-sync")
        self.hub_plays.side_effect = lambda *a, **kw: self.really(self.sup.kinds.get(real), *a, **kw)
        self.report(check(1, "It lands", LANDS) + "\n   - **Covers**: 1")
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "done")
        item = self.items()["repo/one#1"]
        self.assertEqual([code for _, code in self.played()], [LANDS])  # once, on the laptop
        self.assertEqual([l for l in self.launched if l["brief"].startswith("# Bring ")], [])
        self.assertEqual(item["played"]["by"], "hub")
        self.assertIn("1 had already passed on another computer", Path(item["played"]["report"]).read_text())

    def test_its_checks_run_there_on_its_own_commit_and_its_mac_turn_leaves_them_out(self):
        stays = check(2, "The frame time holds", "echo PASS: 8 ms")
        unsaid = check(3, "It looks right", "echo ok", prints=None)
        self.report(check(1, "It lands", LANDS), stays, unsaid)
        self.main_moves("two/other.txt", "another ticket's\n")
        item, handed = self.lands()
        [[commit, code]] = self.played()
        self.assertEqual(code, LANDS)
        self.assertEqual(sh("git", "log", "-1", "--format=%P %s", commit, cwd=self.repo), self.start + " feat: work")
        self.assertNotEqual(commit, item["commit"])  # its own commit, not the one main's move made of it
        self.assertIn("passed on laptop, on the ticket's own commit " + commit[:9], handed)
        self.assertIn("- 1. It lands\n", handed)
        self.assertNotIn(LANDS, handed)
        self.assertTrue(handed.endswith(stays + "\n\n" + unsaid), handed)
        self.assertEqual([n for key, n in self.asked if key == self.mac], [1])  # the Mac's turn came after the play
        self.assertEqual(self.hub.state()["locks"], {})
        report = (Path(item["run"]) / "1.md").read_text()
        self.assertIn("on laptop: tools/play --code", report)
        self.assertIn("1 of its Play checks passed on laptop before it landed", report)
        [worker] = self.workers()[:1]
        self.assertIn("- **Prints**:", worker["brief"])
        self.assertIn("saved pictures, saved physics numbers, replays, frame times", worker["brief"])

    def test_a_check_that_works_on_main_goes_back_to_the_writer_with_both_outputs_and_no_mac_turn(self):
        self.report(check(1, "It lands", LANDS), check(2, "It jumps", BREAKS))
        self.only(1)
        tries = lambda: [l for l in self.workers() if not l["brief"].startswith("# Bring ")]
        locked = []
        self.until(lambda: len(tries()) == 2 and (locked or locked.append([k for k, _ in self.asked]) or True))
        self.assertNotIn(self.mac, locked[0])
        [ticket, _], [again, _], [main, _] = self.played()[:3]
        self.assertEqual((again, main), (ticket, self.start))
        brief = tries()[1]["brief"]
        for words in ("too low: 0.12 m", "PASS: jumps 1.20 m", ticket[:9], self.start[:9], "played on laptop"):
            self.assertIn(words, brief)
        self.until(lambda: self.state_of("repo/one#1") == "done")  # its second try mends it
        self.assertEqual(self.played()[3][0], sh("git", "log", "--format=%H", "-1", self.played()[4][0], cwd=self.repo))
        self.assertIn("No check is left to play", self.handed())

    def test_a_check_that_fails_there_on_main_too_goes_back_once_and_is_then_played_on_the_mac(self):
        never = check(2, "The gamepad joins", NEVER)
        self.report(check(1, "It lands", LANDS), never)
        _, handed = self.lands()
        self.assertEqual([c for _, c in self.played()], [LANDS, NEVER, NEVER] * 2)  # the second try is other work
        self.assertEqual(self.played()[2][0], self.start)
        self.assertEqual(self.items()["repo/one#1"]["tries"], 1)
        again = [l["brief"] for l in self.workers() if not l["brief"].startswith("# Bring ")][1]
        for words in ("a Play check of yours fails, played on laptop: 2. The gamepad joins", "no gamepad here", "Mend the script or the work"):
            self.assertIn(words, again)
        self.assertNotIn("works on main fails", again)
        self.assertTrue(handed.endswith("\n\n" + never), handed)

    def test_the_mac_plays_all_of_it_when_that_computer_is_off(self):
        lands = check(1, "It lands", LANDS)
        self.report(lands)
        hub_devices.switch(self.home, "laptop", False)
        with mock.patch.object(hub_editors, "_transport") as asked:
            self.mac_plays_all(lands)
        asked.assert_not_called()

    def test_the_mac_plays_all_of_it_when_that_computer_is_busy(self):
        lands, jumps = check(1, "It lands", LANDS), check(2, "It jumps", BREAKS)
        self.report(lands, jumps)
        (self.folder / "busy").touch()
        self.mac_plays_all(lands, jumps)
        self.assertEqual(self.played(), [])

    def test_the_mac_plays_all_of_it_when_that_computer_is_silent(self):
        lands = check(1, "It lands", LANDS)
        self.report(lands)
        self.reach([sys.executable, "-c", "import sys; sys.exit(255)"])
        with mock.patch.object(hub_http, "notify") as told:
            self.mac_plays_all(lands)
        self.assertEqual(self.played(), [])
        row = self.hub.state()["agents"]["editor-away:laptop"]  # the owner can see it, and was told once
        self.assertEqual(row["state"], "needs you")
        self.assertEqual([c.args[1] for c in told.call_args_list if "laptop" in c.args[1]], [row["note"]])
        there = mock.Mock(answered=set(), silent={})
        self.sup.runner._away(there, [])  # another project's landing, with no such computer
        self.assertIn("editor-away:laptop", self.hub.state()["agents"])
        there.answered = {"laptop"}
        self.sup.runner._away(there, ["laptop"])
        self.assertNotIn("editor-away:laptop", self.hub.state()["agents"])

    def test_the_mac_plays_all_of_it_when_main_changed_a_file_the_ticket_changes(self):
        lands = check(1, "It lands", LANDS)
        self.report(lands)
        self.write("one/done.txt", (self.repo / "one/level.txt").read_text())
        self.start = self.save("both change it")
        self.main_moves("one/done.txt", "first\n" + (self.repo / "one/level.txt").read_text())
        with mock.patch.object(hub_git, "rebase_tree", wraps=hub_git.rebase_tree) as moved:
            self.mac_plays_all(lands)
        self.assertTrue(moved.called)
        self.assertEqual(self.played(), [])

    def test_a_ticket_that_waits_for_the_mac_plays_once_and_keeps_what_passed(self):
        self.report(check(1, "It lands", LANDS))
        self.assertTrue(self.hub.lock(self.mac, "the owner")["ok"])
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "recheck")
        self.assertEqual(len(self.played()), 1)
        self.write("two/other.txt", "another ticket's\n")
        self.save("another ticket")
        self.hub.unlock(self.mac, "the owner")
        self.sup._update("repo/one#1", recheck_at=0)
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.assertEqual(len(self.played()), 1)
        self.assertIn("No check is left to play", self.handed())

    def test_what_a_play_leaves_changed_there_does_not_stop_the_next_check(self):
        self.report(check(1, "It lands", "echo Unity wrote this >> one/level.txt; " + LANDS), check(2, "It jumps", LANDS))
        _, handed = self.lands()
        self.assertEqual(len(self.played()), 2)
        self.assertIn("No check is left to play", handed)


class PlayableTest(unittest.TestCase):
    """Which checks another computer may play: on the text alone."""

    def test_only_one_plain_command_of_the_project_travels(self):
        for command, args in {
            "tools/play --setup 'spawn-player; spawn Bat 0' --code 'return $\"{x} && y\";'":
                ["tools/play", "--setup", "spawn-player; spawn Bat 0", "--code", 'return $"{x} && y";'],
            "tools/play probes/a.cs": ["tools/play", "probes/a.cs"],
            "tools/compile && tools/play a.cs": None, "tools/play --out $HOME": None, 'tools/play --code "$X"': None,
            "tools/play /Users/me/runs/12/probe.cs": None, "tools/play --out=/tmp/x": None, "tools/play ../a.cs": None,
            "tools/play 'half": None, "tools/play *.cs": None, "tools/play a.cs > out": None, "": None,
        }.items():
            with self.subTest(command):
                self.assertEqual(hub_editors.plain_args(command), args)

    def test_a_probe_shown_in_the_output_is_no_pass(self):
        there = hub_editors.Rehearsal("/nowhere", "/nowhere", Path("/nowhere/1.json"), "t", 1)
        one = hub_editors.Check("1. a", ["tools/play", "--code", 'return "PASS";'], "PASS", 60)
        for output, works in (('running: return "PASS";\nnothing came', False), ('running: return "PASS";\nPASS', True)):
            with mock.patch.object(hub_editors, "run_elsewhere", return_value={"status": "played", "exit_code": 0, "output": output}):
                self.assertEqual(there._one("laptop", "c", one, False)["works"], works)

    def test_the_games_own_reports_are_read_whole_and_stay_on_the_mac(self):
        """Fed the Play checks real workers wrote before a check could say what it prints."""
        reports = [p for p in (REAL_VAULT / "wayfinder" / "sk4te" / "runs").glob("*/*.md") if re.fullmatch(r"\d+", p.stem)]
        read = 0
        for p in sorted(reports)[-400:]:
            text = hub_unity.play_checks(p)
            parts = hub_editors.split_checks(text)
            if text.startswith("**Missing**") or not any(n for n, _ in parts):
                continue
            read += 1
            self.assertEqual("".join("".join(t for _, t in parts).split()), "".join(text.split()), p)
            self.assertEqual([t for n, t in parts if n and hub_editors.playable(str(ROOT), "HEAD", t, [])], [], p)
        if not read:
            self.skipTest("no real report with numbered Play checks here")


if __name__ == "__main__":
    unittest.main()
