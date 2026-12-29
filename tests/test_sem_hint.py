"""The hint after a plain grep for a code name (hooks/sem_hint.py): said when sem knows the name, silent otherwise."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "skills" / "sb" / "hooks" / "sem_hint.py"
sys.path.insert(0, str(HOOK.parent))
import sem_hint  # noqa: E402

SEM = """#!{}
import json, sys
names = sys.argv[sys.argv.index("--") + 1:]
found = lambda n: [] if n == "notThere" else [dict(name=n, type="function", file="src/a.py", start_line=3, end_line=9)]
print(json.dumps(found(names[0]) if len(names) == 1 else [dict(query=n, matches=found(n)) for n in names]))
""".format(sys.executable)


class Detect(unittest.TestCase):
    def names(self, command):
        return [n for _, names in sem_hint.searches({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": "/r"})
                for n in names]

    def test_searches_for_code_names(self):
        for command, names in [
                ("grep -rn 'parseConfig' src", ["parseConfig"]),
                ("rg -n -g '*.ts' parse_config", ["parse_config"]),
                ("git grep -n 'def launch'", ["launch"]),
                ("cd web && grep -rn \"linkRefs\\|kinOf(\" . | head", ["linkRefs", "kinOf"]),
                ("ls; grep -A30 -e 'class TicketRun' hub_run.py 2>/dev/null", ["TicketRun"]),
                ("grep -rn RopeWinch Assets --include='*.cs'", ["RopeWinch"])]:
            with self.subTest(command):
                self.assertEqual(self.names(command), names)

    def test_other_searches(self):
        for command in ["grep -rn 'retry budget' src", "grep -rn TODO src", "grep -n launch a.py", "grep -n 'static class' a.cs", "cat a | grep parseConfig",
                        "grep parseConfig run.log", "grep -n parseConfig \"$F\"", "grep -rn 'parse.*Config' src",
                        "grep -rn 'parseConfig|some words here' src", "sem grep parseConfig", "echo 'grep parseConfig x'",
                        "cat > x.sh <<'EOF'\ngrep -rn parseConfig src\nEOF", "grep 'unclosed", ""]:
            with self.subTest(command):
                self.assertEqual(self.names(command), [])


class Hook(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo, self.cache = self.root / "repo", self.root / "cache"
        (self.repo / ".git").mkdir(parents=True)
        (self.root / "bin").mkdir()
        sem = self.root / "bin" / "sem"
        sem.write_text(SEM)
        sem.chmod(0o755)
        self.env = {"PATH": "{}:/usr/bin:/bin".format(sem.parent), "SEM_CACHE_DIR": str(self.cache),
                    "TMPDIR": str(self.root), "HOME": str(self.root)}

    def index(self):
        with mock.patch.object(Path, "is_file", lambda p: self.cache in p.parents and seen.append(p)), \
                mock.patch.dict(os.environ, self.env):
            seen = []
            sem_hint.indexed(str(self.repo))
        seen[0].parent.mkdir(parents=True)
        seen[0].write_text("")

    def run_hook(self, command="grep -rn parseConfig .", raw=None, **event):
        event = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(self.repo), "session_id": "s", **event}
        r = subprocess.run([sys.executable, str(HOOK)], input=raw or json.dumps(event), capture_output=True, text=True,
                           env=self.env)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        return json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"] if r.stdout else ""

    def test_it_says_where_the_name_is_and_what_to_run(self):
        self.index()
        out = self.run_hook()
        self.assertIn("- parseConfig: function src/a.py:3-9\n", out)
        self.assertIn("`sem find parseConfig --context`", out)

    def test_the_grep_tool_and_only_the_names_sem_finds(self):
        self.index()
        out = self.run_hook(tool_name="Grep", tool_input={"pattern": "notThere|kinOf"})
        self.assertIn("- kinOf: ", out)
        self.assertNotIn("notThere", out)

    def test_silent_without_an_index_a_find_or_a_readable_event(self):
        self.assertEqual(self.run_hook(), "")
        self.index()
        self.assertEqual(self.run_hook("grep -rn notThere ."), "")
        self.assertEqual(self.run_hook(raw="not json"), "")
        self.env["SB_SEM_HINT"] = "0"
        self.assertEqual(self.run_hook(), "")

    def test_a_name_is_told_once_to_each_agent_and_five_hints_are_enough(self):
        self.index()
        self.assertTrue(self.run_hook())
        self.assertEqual(self.run_hook(), "")
        self.assertTrue(self.run_hook(agent_id="sub"))
        said = [bool(self.run_hook("grep -rn nameNumber{} .".format(n))) for n in range(6)]
        self.assertEqual(said, [True] * 4 + [False] * 2)

    def test_the_plugin_runs_it_after_bash_and_grep(self):
        hooks = json.loads((ROOT / "mods/hub-report/hooks/hooks.json").read_text())["hooks"]["PostToolUse"]
        mine = [g for g in hooks if any("sem_hint.py" in h["command"] for h in g["hooks"])]
        self.assertEqual([g["matcher"] for g in mine], ["Bash|Grep"])


if __name__ == "__main__":
    unittest.main()
