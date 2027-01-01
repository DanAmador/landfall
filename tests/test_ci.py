"""GitHub's checks (.github/workflows/checks.yml): the three parts of the full check and a fresh install, each on a Mac
and on Linux; every action is pinned to a commit, and the workflow may only read."""
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from test_landfall import GIT_STUB, REPO

WORKFLOW = (REPO / ".github" / "workflows" / "checks.yml").read_text(encoding="utf-8")
FULL_CHECK = "python3 .sb/check.py --all --${{ matrix.part }}"


def run_scripts(text):
    """The shell script of each `run:` step, in order. No YAML library comes with python3, so read the two forms."""
    lines, out = text.splitlines(), []
    for i, line in enumerate(lines):
        m = re.match(r"^([ -]*)run:\s*(.*)$", line)
        if not m:
            continue
        if m[2] != "|":
            out.append(m[2])
            continue
        block = []
        for below in lines[i + 1:]:
            if below.strip() and len(below) - len(below.lstrip()) <= len(m[1]):
                break
            block.append(below)
        out.append(textwrap.dedent("\n".join(block)).strip())
    return out


def rights_and_pins(text):
    """What in a workflow reaches further than reading the repo, or runs code that can change under it."""
    text = re.sub(r"(^|\s)#.*", "", text)
    found = ["not pinned to a full commit: " + used
             for used in re.findall(r"\buses:\s*([^\s,}]+)", text) if not re.search(r"@[0-9a-f]{40}$", used)]
    if not re.search(r"^permissions:\n  contents: read\n(?!  )", text, re.M):
        found.append("the workflow's permissions are not just `contents: read`")
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = re.match(r"^( *)permissions:\s*(.*)$", line)
        if not m:
            continue
        given = [m[2]] if m[2] else []
        for below in lines[i + 1:]:
            if below.strip() and len(below) - len(below.lstrip()) <= len(m[1]):
                break
            if below.strip():
                given.append(below.split(":", 1)[-1].strip())
        found += ["more than read: " + g for g in given if g not in ("read", "none", "read-all", "{}")]
    found += ["uses " + word for word in ("secrets", "pull_request_target") if re.search(r"\b%s\b" % word, text)]
    return found


class WorkflowTest(unittest.TestCase):
    def test_a_mac_and_a_linux_machine_run_the_full_check_between_them(self):
        for job in re.split(r"(?m)^  (?=\w+:$)", WORKFLOW.split("\njobs:\n")[1])[1:]:  # the check, the install
            systems = re.search(r"^ +os: \[(.+)\]$", job, re.M)[1].split(", ")
            self.assertEqual(sorted(s.split("-")[0] for s in systems), ["macos", "ubuntu"])
            self.assertIn("runs-on: ${{ matrix.os }}", job)
        self.assertIn(FULL_CHECK, run_scripts(WORKFLOW))
        parts = re.search(r"^ +part: \[(.+?)\]", WORKFLOW, re.M)[1].split(", ")
        asked = [subprocess.run([sys.executable, str(REPO / ".sb" / "check.py"), "--all", "--list", *part], text=True,
                                capture_output=True, check=True).stdout.splitlines() for part in ([], *(["--" + p] for p in parts))]
        self.assertEqual(sorted(asked[0]), sorted(sum(asked[1:], [])))  # the parts together are the whole, none twice
        self.assertTrue(len(parts) > 1 and all(asked[1:]))
        # nothing leaves a step out on one system, or lets a failing one pass
        self.assertNotRegex(WORKFLOW, r"(?m)^[ -]*(if|exclude|continue-on-error):")

    def test_both_install_fresh_and_list_the_maps(self):
        install = run_scripts(WORKFLOW)[-1]
        self.assertIn('export HOME="$RUNNER_TEMP/home"', install)
        self.assertLess(install.index("./install.sh --yes"), install.index("landfall map maps"))

    def test_the_install_step_passes_as_written(self):
        """The step's own script, run here: the real install.sh, landfall and map reader on its sample vault."""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp).resolve()
            stubs = d / "stubs"
            stubs.mkdir()
            (stubs / "python3").symlink_to(sys.executable)
            # no network: a git that clones nothing
            (stubs / "git").write_text(GIT_STUB.format(python=sys.executable, lock=str(REPO / "skills-lock.json")))
            (stubs / "git").chmod(0o755)
            r = subprocess.run(["bash", "-eo", "pipefail", "-c", run_scripts(WORKFLOW)[-1]], cwd=REPO,
                               capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL,
                               env={"RUNNER_TEMP": str(d), "HOME": str(d / "unused"),
                                    "PATH": os.pathsep.join([str(stubs), "/usr/bin", "/bin"])})
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("A sample map", r.stdout)

    def test_the_actions_are_pinned_and_the_rights_are_read_only(self):
        self.assertEqual(rights_and_pins(WORKFLOW), [])

    def test_a_loose_pin_or_a_wider_right_is_found(self):
        def broken(old, new):
            self.assertIn(old, WORKFLOW)
            return rights_and_pins(WORKFLOW.replace(old, new, 1))

        sha = re.search(r"actions/checkout@([0-9a-f]{40})", WORKFLOW)[1]
        for loose in ("v7", "main", sha[:7]):
            self.assertIn("not pinned", broken("actions/checkout@" + sha, "actions/checkout@" + loose)[0])
        self.assertTrue(broken("contents: read", "contents: write"))
        self.assertTrue(broken("  contents: read\n", "  contents: read\n  issues: write\n"))
        self.assertTrue(broken("permissions:\n  contents: read\n", ""))
        self.assertTrue(broken("    runs-on:", "    permissions: write-all\n    runs-on:"))
        self.assertTrue(broken("    runs-on:", "    permissions:\n      id-token: write\n    runs-on:"))
        self.assertTrue(broken("    runs-on:", "    env:\n      T: ${{ secrets.T }}\n    runs-on:"))


if __name__ == "__main__":
    unittest.main()
