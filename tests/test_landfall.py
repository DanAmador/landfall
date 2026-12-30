"""The short `landfall` command (bin/landfall): what it runs and passes on, that a claim made with it is seen, and
what install.sh links into an empty home."""
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "skills" / "sb" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import hub_cli  # noqa: E402


class LauncherTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name).resolve()
        self.vault, self.elsewhere = d / "vault", d / "some where"
        for folder in (self.vault, self.elsewhere, d / "path dir"):
            folder.mkdir()
        # a link to a relative link to the launcher, as a PATH folder may hold it
        (d / "path dir" / "first").symlink_to(os.path.relpath(REPO / "bin" / "landfall", d / "path dir"))
        self.landfall = d / "path dir" / "landfall"
        self.landfall.symlink_to("first")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("SB_")}
        self.env.update(HOME=str(d), SB_VAULT=str(self.vault), SB_HUB_HOME=str(d / "hub"), SB_HUB_PORT="1")

    def run_in_elsewhere(self, *cmd):
        r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, cwd=self.elsewhere, env=self.env,
                           timeout=60)
        return r.returncode, r.stdout, r.stderr

    def same(self, tool, script, *args):
        got = self.run_in_elsewhere(self.landfall, tool, *args)
        self.assertEqual(got, self.run_in_elsewhere(*script, *args))
        return got

    def test_map_is_sbmap_with_its_arguments_output_and_exit_code(self):
        sbmap = (sys.executable, SCRIPTS / "sbmap.py")
        self.same("map", sbmap)
        code, _, err = self.same("map", sbmap, "show", "no such/map $x *", "1")
        self.assertNotEqual(code, 0)
        self.assertIn("no such/map $x *", err)

    def test_hub_is_sbhub_with_its_output_and_exit_code(self):
        sbhub = (sys.executable, SCRIPTS / "sbhub.py")
        code, out, _ = self.same("hub", sbhub, "--help")
        self.assertEqual(code, 0)
        self.assertIn("queue", out)
        self.assertNotEqual(self.same("hub", sbhub, "no-such-command")[0], 0)

    def test_service_is_the_service_script(self):
        self.same("service", (SCRIPTS / "sbhub_service.sh",), "no-such-command")

    def test_no_argument_prints_the_three_and_an_unknown_one_fails(self):
        code, out, _ = self.run_in_elsewhere(self.landfall)
        self.assertEqual(code, 0)
        for tool in ("map", "hub", "service"):
            self.assertIn("landfall " + tool, out)
        code, out, err = self.run_in_elsewhere(self.landfall, "mapp")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("unknown command: mapp", err)


class ClaimTest(unittest.TestCase):
    def test_a_landfall_claim_names_the_ticket(self):
        with tempfile.TemporaryDirectory() as d:
            issues = Path(d) / "wayfinder" / "repo" / "effort" / "issues"
            issues.mkdir(parents=True)
            (issues / "012 One short command.md").write_text("")
            for cmd in ('landfall map claim repo/effort 012 --by "me"',
                        "cd /x && ~/.local/bin/landfall map claim repo/effort 012"):
                self.assertEqual(hub_cli.claimed_ticket(cmd, vault=d), "One short command")
            self.assertIsNone(hub_cli.claimed_ticket("landfall map show repo/effort 012", vault=d))
            self.assertIsNone(hub_cli.claimed_ticket("landfall hub claim repo/effort 012", vault=d))
            self.assertIsNone(hub_cli.claimed_ticket("landfall map", vault=d))


class SkillTest(unittest.TestCase):
    def test_landfall_points_at_sbs_skill_with_the_same_hint(self):
        folder = REPO / "skills" / "landfall"
        thin = (folder / "SKILL.md").read_text(encoding="utf-8")
        full = (REPO / "skills" / "sb" / "SKILL.md").read_text(encoding="utf-8")
        target = re.search(r"\]\(([^)]*SKILL\.md)\)", thin)
        self.assertIsNotNone(target)
        self.assertEqual((folder / target[1]).resolve(), REPO / "skills" / "sb" / "SKILL.md")
        for key in ("argument-hint", "disable-model-invocation"):
            line = re.compile("^{}: .+$".format(key), re.M)
            self.assertEqual(line.search(thin)[0], line.search(full)[0])
        self.assertIn("\nname: landfall\n", thin)


GIT_STUB = """#!{python}
import json, os, sys
if "clone" in sys.argv:  # no network: the folders install.sh copies each pinned skill from
    for skill in json.load(open({lock!r}))["skills"].values():
        os.makedirs(os.path.join(sys.argv[-1], os.path.dirname(skill["skillPath"]) or "."), exist_ok=True)
"""


class InstallTest(unittest.TestCase):
    def install(self, on_path=False):
        """install.sh with an empty HOME: no terminal, no claude, no agy, and a git that clones nothing."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name).resolve()
        home, stubs = d / "home", d / "stubs"
        home.mkdir()
        stubs.mkdir()
        (stubs / "python3").symlink_to(sys.executable)
        (stubs / "git").write_text(GIT_STUB.format(python=sys.executable, lock=str(REPO / "skills-lock.json")))
        (stubs / "git").chmod(0o755)
        path = [str(stubs), "/usr/bin", "/bin"] + ([str(home / ".local" / "bin")] if on_path else [])
        r = subprocess.run(["bash", str(REPO / "install.sh")], capture_output=True, text=True, timeout=120,
                           stdin=subprocess.DEVNULL, env={"HOME": str(home), "PATH": os.pathsep.join(path)})
        self.assertEqual(r.returncode, 0, r.stderr)
        return home, r.stdout

    def test_the_command_is_linked_and_no_shell_file_is_written(self):
        home, out = self.install()
        link = home / ".local" / "bin" / "landfall"
        self.assertEqual(link.resolve(), REPO / "bin" / "landfall")
        self.assertIn('export PATH="$HOME/.local/bin:$PATH"', out)
        for name in (".profile", ".bash_profile", ".bashrc", ".zshrc", ".zprofile", ".zshenv"):
            self.assertFalse((home / name).exists(), name)
        r = subprocess.run([str(link)], capture_output=True, text=True, cwd=home)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_landfall_and_sb_are_in_all_three_skill_folders(self):
        home, _ = self.install()
        for folder in (".agents/skills", ".claude/skills", ".gemini/config/skills"):
            for name in ("sb", "landfall"):
                skill = home / folder / name
                self.assertEqual(skill.resolve(), REPO / "skills" / name, skill)
                self.assertTrue((skill / "SKILL.md").is_file(), skill)
            # the file /landfall says to read, as an agent finds it from the linked folder
            self.assertTrue(os.path.isfile(os.path.join(home / folder / "landfall", "../sb/SKILL.md")), folder)

    def test_nothing_to_add_when_the_folder_is_on_path(self):
        self.assertNotIn("export PATH", self.install(on_path=True)[1])


if __name__ == "__main__":
    unittest.main()
