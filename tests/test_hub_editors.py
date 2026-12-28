"""Fixed editor folder on another computer (hub_editors.py): initial sync, incremental updates with untracked Library
intact, setting the owner's own work there aside before it moves, and recovery from a cut-off transfer."""
import base64
import contextlib
import io
import os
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
import hub_devices  # noqa: E402
import hub_editors  # noqa: E402
import hub_relay  # noqa: E402
import sbhub  # noqa: E402
import hub_cli  # noqa: E402
import hub_providers  # noqa: E402
from helpers import free_port, SCRIPT  # noqa: E402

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
        next_sha = self._commit("play", "#!/bin/sh\ntouch busy\nsleep 1\nrm busy\nprintf picture > shot.png\n")
        results = []
        worker = threading.Thread(target=lambda: results.append(self._play(next_sha)))
        worker.start()
        try:
            deadline = time.monotonic() + 10
            while not (self.folder / "busy").exists() and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertTrue((self.folder / "busy").exists())
            self.assertEqual(self._play(next_sha)["status"], "not played")
        finally:
            worker.join(timeout=15)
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
        result = self._play(next_sha, timeout=5, idle_timeout=5, sync_timeout=3)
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
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if key not in hub_cli.call(self.port, "/api/state")[1]["locks"]:
                break
            time.sleep(.2)
        self.assertNotIn(key, hub_cli.call(self.port, "/api/state")[1]["locks"])


if __name__ == "__main__":
    unittest.main()
