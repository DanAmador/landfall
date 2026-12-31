"""POST /api/map/close: close a finished map through sbmap, refuse open/claimed/queued/running, and stay gone on restart."""
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import SBMAP, free_port  # noqa: E402
from sbhub import Hub, make_handler  # noqa: E402


class MapCloseTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault = self.root / "Vault"
        self.repo = self.root / "repo"
        self.home = self.root / "hub"
        (self.vault / "wayfinder").mkdir(parents=True)
        self.repo.mkdir()
        self.home.mkdir()
        patcher = mock.patch.dict(os.environ, {"SB_VAULT": str(self.vault), "SB_HUB_NOTIFY": "0"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sb("init", "repo/done", "--title", "Done map", "--why", "Why.", "--destination", "There.", "--repo", str(self.repo))
        done_num = self._new_ticket("repo/done", "Finished task", "a/")
        self.sb("resolve", "repo/done", done_num, "--gist", "Done.", "--answer", "Finished.", "--no-sync")

        self.sb("init", "repo/open", "--title", "Open map", "--why", "Why.", "--destination", "There.", "--repo", str(self.repo))
        self.open_num = self._new_ticket("repo/open", "Still open", "b/")

        self.sb("init", "repo/queued", "--title", "Queued map", "--why", "Why.", "--destination", "There.", "--repo", str(self.repo))
        self.queued_num = self._new_ticket("repo/queued", "Queued task", "c/")
        self.sb("resolve", "repo/queued", self.queued_num, "--gist", "Done.", "--answer", "Finished.", "--no-sync")

        self.hub, self.port = self._start_hub()

    def _start_hub(self):
        hub = Hub(self.home)
        self.addCleanup(hub.stop_inbox)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", free_port()), make_handler(hub))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return hub, server.server_address[1]

    def sb(self, *args):
        r = subprocess.run([sys.executable, str(SBMAP), *args], capture_output=True, text=True, cwd=self.vault)
        self.assertEqual(r.returncode, 0, "sbmap {} failed:\n{}\n{}".format(" ".join(args), r.stdout, r.stderr))
        return r.stdout

    def _new_ticket(self, map_name, title, path):
        self.sb("new", map_name, "--title", title, "--why", "Because.", "--done-when", "1. Command: the test works.",
                "--paths", path, "--no-sync")
        rows = json.loads(self.sb("tickets", "--json", "--map", map_name))["tickets"]
        return "{:03d}".format(next(t["num"] for t in rows if t["title"] == title))

    def call(self, path, data=None, port=None):
        url = "http://127.0.0.1:{}{}".format(port or self.port, path)
        req = urllib.request.Request(url) if data is None else urllib.request.Request(
            url, json.dumps(data).encode(), {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def test_finished_map_closes_to_archive_and_stops_listing_even_after_restart(self):
        # Prime the map cache before closing so we verify cache invalidation too
        code, before = self.call("/api/map?map=repo/done")
        self.assertEqual(code, 200)
        self.assertEqual(before["map"], "repo/done")
        # the left list's rows to close: every ticket ended (repo/queued's too), never one with an open ticket
        self.assertEqual(self.call("/api/maps/finished"), (200, ["repo/done", "repo/queued"]))

        code, body = self.call("/api/map/close", {"map": "repo/done"})
        self.assertEqual(code, 200, body)
        self.assertEqual(body, {"ok": True})

        archived = self.vault / "wayfinder" / "repo" / "archive" / "done"
        self.assertTrue((archived / "report.md").is_file())
        self.assertTrue((archived / "map.md").is_file())
        self.assertFalse((self.vault / "wayfinder" / "repo" / "done").exists())

        code, tickets = self.call("/api/tickets")
        self.assertEqual(code, 200)
        self.assertNotIn("repo/done", {t["map"] for t in tickets})
        self.assertEqual(self.call("/api/maps/finished"), (200, ["repo/queued"]))
        code, missing = self.call("/api/map?map=repo/done")
        self.assertEqual(code, 404, missing)

        # Restart a fresh hub on the same home and vault: closed map stays absent
        self.hub.stop_inbox()
        _, port2 = self._start_hub()
        code, tickets2 = self.call("/api/tickets", port=port2)
        self.assertEqual(code, 200)
        self.assertNotIn("repo/done", {t["map"] for t in tickets2})
        self.assertEqual(self.call("/api/maps/finished", port=port2), (200, ["repo/queued"]))
        code, missing2 = self.call("/api/map?map=repo/done", port=port2)
        self.assertEqual(code, 404, missing2)

    def test_open_or_claimed_ticket_is_refused_in_sbmap_words_and_nothing_moves(self):
        code, body = self.call("/api/map/close", {"map": "repo/open"})
        self.assertEqual(code, 400)
        self.assertFalse(body["ok"])
        self.assertIn("still open or claimed", body["error"])
        self.assertTrue((self.vault / "wayfinder" / "repo" / "open" / "map.md").is_file())
        self.assertFalse((self.vault / "wayfinder" / "repo" / "archive" / "open").exists())

        self.assertNotIn("repo/open", self.call("/api/maps/finished")[1])
        self.sb("claim", "repo/open", self.open_num, "--by", "worker-1", "--no-sync")
        code, body = self.call("/api/map/close", {"map": "repo/open"})
        self.assertEqual(code, 400)
        self.assertIn("still open or claimed", body["error"])
        self.assertFalse((self.vault / "wayfinder" / "repo" / "archive" / "open").exists())

    def test_queued_or_running_item_is_refused_before_sbmap_is_called(self):
        with self.hub._lock:
            self.hub._data["queue"]["items"].append({
                "key": "repo/queued#{}".format(int(self.queued_num)), "kind": "ticket", "agent": None, "state": "queued",
                "note": "", "commit": None, "tries": 0, "started": None, "ended": None,
            })
        code, body = self.call("/api/map/close", {"map": "repo/queued"})
        self.assertEqual(code, 400)
        self.assertFalse(body["ok"])
        self.assertIn("queued", body["error"])
        self.assertTrue((self.vault / "wayfinder" / "repo" / "queued" / "map.md").is_file())
        self.assertFalse((self.vault / "wayfinder" / "repo" / "archive" / "queued").exists())

        with self.hub._lock:
            self.hub._data["queue"]["items"][0]["state"] = "running"
        code, body = self.call("/api/map/close", {"map": "repo/queued"})
        self.assertEqual(code, 400)
        self.assertIn("running", body["error"])
        self.assertFalse((self.vault / "wayfinder" / "repo" / "archive" / "queued").exists())


if __name__ == "__main__":
    unittest.main()
