"""The queue's loop is one class made of parts (hub_sup_*.py, hub_supervisor.py). Each part stays small, loads on its
own, and calls only the parts under it, but for the few hooks the lowest part declares."""
import ast
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"
PARTS = ("hub_sup_base", "hub_sup_accounts", "hub_sup_landing", "hub_sup_mending", "hub_sup_bundles", "hub_sup_reviews",
         "hub_sup_starts", "hub_supervisor")  # lowest first
MOST_LINES = 1000


def methods(part):
    """{method: its def} of the part's one class with methods; the base's declared hooks are left out."""
    tree = ast.parse((SCRIPTS / (part + ".py")).read_text(encoding="utf-8"))
    return {f.name: f for c in tree.body if isinstance(c, ast.ClassDef) for f in c.body
            if isinstance(f, ast.FunctionDef) and c.name[0] != "_" and f.name != "__init__"
            and not (isinstance(f.body[0], ast.Raise) and part == "hub_sup_base")}


class Parts(unittest.TestCase):
    def test_all_parts_are_listed_and_none_grows_back_into_one_big_file(self):
        self.assertEqual({p.stem for p in SCRIPTS.glob("hub_sup*.py")}, set(PARTS))
        for part in PARTS:
            with self.subTest(part):
                self.assertLessEqual(len((SCRIPTS / (part + ".py")).read_text(encoding="utf-8").splitlines()), MOST_LINES)

    def test_each_method_is_written_once(self):
        seen = [m for part in PARTS for m in methods(part)]
        self.assertEqual(sorted(seen), sorted(set(seen)))

    def test_a_part_calls_only_the_parts_under_it_and_the_declared_hooks(self):
        at = {m: i for i, part in enumerate(PARTS) for m in methods(part)}
        base = ast.parse((SCRIPTS / "hub_sup_base.py").read_text(encoding="utf-8"))
        hooks = {f.name for c in base.body if isinstance(c, ast.ClassDef) for f in c.body
                 if isinstance(f, ast.FunctionDef) and isinstance(f.body[0], ast.Raise)}
        up = {(PARTS[i], a.attr) for i, part in enumerate(PARTS) for f in methods(part).values() for a in ast.walk(f)
              if isinstance(a, ast.Attribute) and isinstance(a.value, ast.Name) and a.value.id == "self"
              and at.get(a.attr, 0) > i and a.attr not in hooks}
        self.assertEqual(up, set())

    def test_each_part_loads_first(self):
        def load(part):
            return part, subprocess.run([sys.executable, "-c", "import " + part], cwd=SCRIPTS, capture_output=True, text=True)
        with ThreadPoolExecutor(4) as pool:
            for part, r in pool.map(load, (*PARTS, "hub_start_pass")):
                self.assertEqual((part, r.returncode, r.stderr), (part, 0, ""))


if __name__ == "__main__":
    unittest.main()
