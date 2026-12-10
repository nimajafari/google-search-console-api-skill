"""Repository consistency checks (the conventions in AGENTS.md). Standard library only; the YAML
frontmatter test also parses with PyYAML when it is installed (CI installs it)."""
from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = ROOT / "skills" / "google-search-console-api"
SKILL_MD = SKILL_DIR / "SKILL.md"

MANIFESTS = [
    ".claude-plugin/plugin.json",
    ".antigravity-plugin/plugin.json",
    ".cursor-plugin/plugin.json",
    "codex/.codex-plugin/plugin.json",
    "gemini-extension.json",
]


def frontmatter(text: str) -> str:
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    if not m:
        raise AssertionError("SKILL.md has no YAML frontmatter")
    return m.group(1)


def script_version() -> str:
    text = (SKILL_DIR / "scripts" / "gsc.py").read_text(encoding="utf-8")
    return re.search(r'^__version__ = "([^"]+)"', text, re.M).group(1)


class VersionTest(unittest.TestCase):
    def test_versions_match(self):
        want = script_version()
        for rel in MANIFESTS:
            with self.subTest(manifest=rel):
                data = json.loads((ROOT / rel).read_text(encoding="utf-8"))
                self.assertEqual(data["version"], want)
        fm = frontmatter(SKILL_MD.read_text(encoding="utf-8"))
        self.assertRegex(fm, rf'(?m)^\s+version:\s*"{re.escape(want)}"\s*$')


class SkillTest(unittest.TestCase):
    def test_skill_md_under_500_lines(self):
        self.assertLess(len(SKILL_MD.read_text(encoding="utf-8").splitlines()), 500)

    def test_frontmatter(self):
        fm = frontmatter(SKILL_MD.read_text(encoding="utf-8"))
        self.assertRegex(fm, r"(?m)^name: google-search-console-api$")
        try:
            import yaml  # type: ignore
        except ImportError:
            self.skipTest("PyYAML not installed; structural checks only")
        data = yaml.safe_load(fm)
        self.assertEqual(data["name"], SKILL_DIR.name)
        self.assertTrue(0 < len(data["description"]) <= 1024)

    def test_reference_links_resolve(self):
        text = SKILL_MD.read_text(encoding="utf-8")
        links = re.findall(r"\]\((references/[^)]+)\)", text)
        self.assertTrue(links)
        for rel in links:
            with self.subTest(link=rel):
                self.assertTrue((SKILL_DIR / rel).is_file())

    def test_codex_skills_link(self):
        self.assertEqual((ROOT / "codex" / "skills").resolve(), (ROOT / "skills").resolve())


if __name__ == "__main__":
    unittest.main()
