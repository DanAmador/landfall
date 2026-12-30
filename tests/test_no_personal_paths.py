"""No tracked file holds a real person's home folder path: it works on that machine only, and it names the person.
A test, fixture or doc that needs a home folder uses one of MADE_UP."""
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

MADE_UP = frozenset({
    "me", "sam", "x", "someone",
    "bokken",  # Unity's own build machine, in the stack traces of every Editor log
})
# The name after a home folder root: /Users/n, /home/n, C:\Users\n (backslashes doubled in JSON too), %2FUsers%2Fn, and
# the folder name Claude makes of a path, -Users-n-. A lower-case `home` counts only where a path starts, so a
# source folder of that name (src/home/card.tsx) is not one.
HOME = re.compile(r"(?:(?:/|%2F|\\+)Users(?:/|%2F|\\+)"
                  r"|(?<![\w.-])(?:/|%2F)home(?:/|%2F)"
                  r"|(?<![A-Za-z0-9])-Users-"
                  r"|(?<=/)-home-)"
                  r"(\w[\w.]*(?:-\w+)*)")


def personal_paths(root):
    """`file:line: path` for every home folder of a person in a file git tracks under `root`."""
    listed = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True).stdout
    found = []
    for name in filter(None, listed.decode().split("\0")):
        file = Path(root) / name
        if not file.is_file():  # deleted, not yet committed
            continue
        for number, line in enumerate(file.read_bytes().decode("utf-8", "replace").split("\n"), 1):
            for m in HOME.finditer(line):
                # a folder-name slug runs on past the user: -Users-sam-Documents
                user = m[1].split("-")[0] if m[0].lstrip("/").startswith("-") else m[1]
                if user.rstrip(".") not in MADE_UP:
                    found.append(f"{name}:{number}: {m[0]}")
    return found


class NoPersonalPathsTest(unittest.TestCase):
    def test_no_tracked_file_holds_a_real_persons_home_folder(self):
        found = personal_paths(REPO)
        self.assertEqual(found, [], f"use a path inside the repo, or a made-up user ({', '.join(sorted(MADE_UP))}):\n"
                                    + "\n".join(found[:40]))

    def test_a_tracked_file_holding_one_is_named(self):
        # joined here, so this file holds no such path itself
        u, h, bs = "Users", "home", "\\"
        real = [f"/{u}/pat/code", f'"/{h}/pat"', f"SB_VAULT=/{h}/pat.smith/vault", f"C:{bs}{u}{bs}pat{bs}x",
                f"C:{bs * 2}{u}{bs * 2}pat", f"path=%2F{u}%2Fpat%2Fx", f"/tmp/claude-501/-{u}-pat-Documents/a",
                f"~/.claude/projects/-{h}-pat-code", f"file:///{u}/pat"]
        fine = [f"/{u}/sam/code", f"/{h}/me", f"/fixture/{h}/.codex", f"src/{h}/card.tsx", f"bring-{h}-375",
                f"/tmp/-{u}-sam-Documents", f"/{h}/*", f"under /{u}/x."]
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["git", "init", "-q", d], check=True)
            Path(d, "planted.txt").write_text("\n".join(real + fine))
            Path(d, "untracked.txt").write_text(real[0])
            subprocess.run(["git", "-C", d, "add", "planted.txt"], check=True)
            lines = [int(f.split(":")[1]) for f in personal_paths(d)]
        self.assertEqual(lines, list(range(1, len(real) + 1)))


if __name__ == "__main__":
    unittest.main()
