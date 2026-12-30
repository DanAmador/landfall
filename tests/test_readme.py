"""The front page: every relative link leads to a file, and every `landfall` command it names exists."""
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAGES = [ROOT / "README.md", ROOT / "docs" / "how-it-works.md"]


def commands(text: str) -> set[tuple[str, str]]:
    return set(re.findall(r"\blandfall (map|hub|service) ([a-z][a-z-]*)", text))


class Readme(unittest.TestCase):
    def test_links_lead_to_files(self) -> None:
        for page in PAGES:
            for target in re.findall(r"\]\(([^)#\s]+)[^)]*\)", page.read_text()):
                if "://" not in target:
                    self.assertTrue((page.parent / target).exists(), f"{page.name}: {target}")

    def test_commands_exist(self) -> None:
        scripts = ROOT / "skills" / "sb" / "scripts"
        helps = {k: subprocess.run([str(ROOT / "bin" / "landfall"), k, "--help"], stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, timeout=60).stdout  # map prints its help as an error
                 for k in ("map", "hub")}
        helps["service"] = (scripts / "sbhub_service.sh").read_text()
        for page in PAGES:
            for part, verb in commands(page.read_text()):
                self.assertRegex(helps[part], rf"(?<![\w-]){re.escape(verb)}(?![\w-])", f"{page.name}: landfall {part} {verb}")


if __name__ == "__main__":
    unittest.main()
