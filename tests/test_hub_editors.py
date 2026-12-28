"""Fixed editor folder on another computer (hub_editors.py): initial sync, incremental updates with untracked Library
intact, saving dirty tracked files to a patch beside the folder, and recovery from a cut-off transfer."""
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


class EditorsTest(unittest.TestCase):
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

    def test_syncs_asked_commit_then_newer_keeping_untracked_library_and_git_config(self):
        c2 = self._commit("Assets/scene.unity", "scene v2\n", "v2")

        # 1. Sync specifically to c1 via CLI
        code, out, err = self._cli("editor", "laptop", str(self.repo), self.c1)
        self.assertEqual(code, 0, err)
        expected_folder = (self.there / "sb-editor" / "camino").resolve()
        self.assertEqual(out.strip(), "{}  {}".format(expected_folder.as_posix(), self.c1))
        self.assertEqual(sh("git", "rev-parse", "HEAD", cwd=expected_folder), self.c1)
        self.assertEqual((expected_folder / "Assets" / "scene.unity").read_text(encoding="utf-8"), "scene v1\n")

        # core.autocrlf=false and core.longpaths=true set before first checkout (despite global autocrlf=true)
        self.assertEqual(sh("git", "config", "--local", "core.autocrlf", cwd=expected_folder), "false")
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
        self.assertIn("saved local changes to", err)
        self.assertEqual(sh("git", "rev-parse", "HEAD", cwd=folder), c2)
        self.assertEqual((folder / "Assets" / "scene.unity").read_text(encoding="utf-8"), "scene v2 from mac\n")
        self.assertEqual(lib_file.read_text(encoding="utf-8"), "keep-me\n")

        patches = sorted(folder.parent.glob("camino-*.patch"))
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

    def test_untracked_file_colliding_with_new_commit_is_saved_to_patch(self):
        first = hub_editors.sync(self.home, "laptop", self.repo, self.c1)
        folder = Path(first["folder"])
        lib_file = folder / "Library" / "keep.bin"
        lib_file.parent.mkdir()
        lib_file.write_text("keep-library\n", encoding="utf-8")

        clash = folder / "Assets" / "new_asset.txt"
        clash.write_text("made on laptop\n", encoding="utf-8")
        c2 = self._commit("Assets/new_asset.txt", "from mac\n", "add new_asset")

        res = hub_editors.sync(self.home, "laptop", self.repo, c2)
        self.assertEqual(res["commit"], c2)
        self.assertIsNotNone(res["patch"])
        self.assertEqual(clash.read_text(encoding="utf-8"), "from mac\n")
        self.assertEqual(lib_file.read_text(encoding="utf-8"), "keep-library\n")

        patch_path = Path(res["patch"])
        patch_text = patch_path.read_text(encoding="utf-8")
        self.assertIn("made on laptop", patch_text)
        self.assertNotIn("keep-library", patch_text)

        verify_dir = self.root / "verify-untracked-patch"
        sh("git", "clone", "-q", str(self.repo), str(verify_dir))
        sh("git", "checkout", "-q", "--detach", self.c1, cwd=verify_dir)
        sh("git", "apply", "--check", str(patch_path), cwd=verify_dir)


    def _project(self):
        for name, body in {
            "ready": 'test ! -e busy',
            "after": 'test ! -e change-head || git checkout --detach HEAD^; test ! -e change-content || echo changed > Assets/lf.txt',
            "play": 'echo played; printf picture > shot.png; exit 7',
        }.items():
            path = self.repo / name
            path.write_text("#!/bin/sh\n" + body + "\n")
            path.chmod(0o755)
        (self.repo / ".gitignore").write_text("busy\nshot.png\nchange-head\nchange-content\n")
        (self.repo / ".sb").mkdir()
        (self.repo / ".sb/project.toml").write_text('version = 1\n[tool]\nlock = "tool:camino"\n[elsewhere]\nready = "ready"\nafter_update = "after"\n')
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
        key = "tool:camino@laptop"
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
