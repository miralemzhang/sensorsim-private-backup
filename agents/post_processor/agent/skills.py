"""Skills loader adapted from nanobot."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


class SkillsLoader:
    """Loads and manages domain-specific SKILL.md files."""

    def __init__(self, workspace: Path, builtin_skills_dir: Path | None = None) -> None:
        self._workspace_skills = workspace / "skills" if workspace else None
        self._builtin_skills = builtin_skills_dir

    def list_skills(self) -> list[dict[str, str]]:
        """List all available skills."""
        skills = []
        seen = set()

        for source, base in [("workspace", self._workspace_skills), ("builtin", self._builtin_skills)]:
            if base is None or not base.exists():
                continue
            for skill_dir in sorted(base.iterdir()):
                if not skill_dir.is_dir():
                    continue
                skill_file = skill_dir / "SKILL.md"
                if not skill_file.exists():
                    continue
                name = skill_dir.name
                if name in seen:
                    continue
                seen.add(name)

                meta = self._get_skill_meta(skill_file)
                skills.append({
                    "name": name,
                    "path": str(skill_file),
                    "source": source,
                    "description": meta.get("description", name),
                })
        return skills

    def load_skill(self, name: str) -> str | None:
        """Load a skill's content by name."""
        for base in [self._workspace_skills, self._builtin_skills]:
            if base is None:
                continue
            skill_file = base / name / "SKILL.md"
            if skill_file.exists():
                return skill_file.read_text(encoding="utf-8")
        return None

    def load_skills_for_context(self, skill_names: list[str]) -> str:
        """Load multiple skills and format for context inclusion."""
        parts = []
        for name in skill_names:
            content = self.load_skill(name)
            if content:
                parts.append(f"<skill name=\"{name}\">\n{content}\n</skill>")
        return "\n\n".join(parts)

    def build_skills_summary(self) -> str:
        """Build XML-formatted skills summary for system prompt."""
        skills = self.list_skills()
        if not skills:
            return ""
        lines = ["<available_skills>"]
        for s in skills:
            lines.append(f'  <skill name="{s["name"]}" source="{s["source"]}">{s["description"]}</skill>')
        lines.append("</available_skills>")
        return "\n".join(lines)

    def get_always_skills(self) -> list[str]:
        """Get skills marked with always=true."""
        always = []
        for skill_info in self.list_skills():
            skill_file = Path(skill_info["path"])
            meta = self._get_skill_meta(skill_file)
            nanobot_meta = meta.get("nanobot", {})
            if isinstance(nanobot_meta, str):
                import json
                try:
                    nanobot_meta = json.loads(nanobot_meta)
                except Exception:
                    nanobot_meta = {}
            if nanobot_meta.get("always", False):
                always.append(skill_info["name"])
        return always

    def _get_skill_meta(self, skill_file: Path) -> dict[str, Any]:
        """Parse frontmatter from SKILL.md."""
        try:
            content = skill_file.read_text(encoding="utf-8")
        except Exception:
            return {}

        match = re.match(r"^---\s*\n(.*?)\n---", content, re.DOTALL)
        if not match:
            return {}

        try:
            import yaml
            return yaml.safe_load(match.group(1)) or {}
        except Exception:
            # Fallback: simple key: value parsing
            meta = {}
            for line in match.group(1).split("\n"):
                if ":" in line:
                    k, v = line.split(":", 1)
                    meta[k.strip()] = v.strip().strip("'\"")
            return meta
