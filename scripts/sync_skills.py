"""Skill management and synchronization for job-agent project."""

import json
import shutil
from pathlib import Path
from typing import Optional


class SkillManager:
    """Manage skill definitions and sync across agent config directories."""

    def __init__(self, project_root: Path):
        """Initialize skill manager with project root."""
        self.project_root = Path(project_root)
        self.skills_dir = self.project_root / "skills"
        self.claude_skills_dir = self.project_root / ".claude" / "skills"
        self.codex_skills_dir = self.project_root / ".agents" / "skills"

    def ensure_directories(self) -> None:
        """Create all required skill directories."""
        self.skills_dir.mkdir(exist_ok=True)
        self.claude_skills_dir.mkdir(parents=True, exist_ok=True)
        self.codex_skills_dir.mkdir(parents=True, exist_ok=True)

    def sync_to_claude(self, skill_name: str) -> None:
        """Sync skill from skills/ to .claude/skills/."""
        source = self.skills_dir / f"{skill_name}.md"
        dest = self.claude_skills_dir / f"{skill_name}.md"

        if not source.exists():
            raise FileNotFoundError(f"Skill not found: {source}")

        shutil.copy2(source, dest)
        print(f"✓ Synced {skill_name} to .claude/skills/")

    def sync_to_codex(self, skill_name: str) -> None:
        """Sync skill from skills/ to .agents/skills/."""
        source = self.skills_dir / f"{skill_name}.md"
        dest = self.codex_skills_dir / f"{skill_name}.md"

        if not source.exists():
            raise FileNotFoundError(f"Skill not found: {source}")

        shutil.copy2(source, dest)
        print(f"✓ Synced {skill_name} to .agents/skills/")

    def sync_all(self) -> None:
        """Sync all skills to both agent directories."""
        self.ensure_directories()
        
        if not self.skills_dir.exists():
            print(f"No skills directory found at {self.skills_dir}")
            return

        for skill_file in self.skills_dir.glob("*.md"):
            skill_name = skill_file.stem
            try:
                self.sync_to_claude(skill_name)
                self.sync_to_codex(skill_name)
            except Exception as e:
                print(f"✗ Failed to sync {skill_name}: {e}")

    def list_skills(self) -> list[str]:
        """List all available skills."""
        if not self.skills_dir.exists():
            return []
        
        # 排除 AGENTS.md 和 index.json
        return [
            f.stem for f in self.skills_dir.glob("*.md")
            if f.stem not in ("AGENTS", "CLAUDE")
        ]

    def create_index(self) -> dict:
        """Create a skills index JSON file."""
        skills = self.list_skills()
        index = {
            "skills": skills,
            "count": len(skills),
            "metadata": {
                "project": "job-agent",
                "purpose": "BOSS action operations and database query reference"
            }
        }
        return index

    def save_index(self) -> Path:
        """Save skills index to all agent directories."""
        index = self.create_index()
        
        # Save to main skills dir
        index_file = self.skills_dir / "index.json"
        index_file.write_text(json.dumps(index, indent=2, ensure_ascii=False))
        
        # Save to agent directories
        for agent_dir in [self.claude_skills_dir, self.codex_skills_dir]:
            agent_index = agent_dir / "index.json"
            agent_index.write_text(json.dumps(index, indent=2, ensure_ascii=False))
        
        return index_file


if __name__ == "__main__":
    import sys
    
    project_root = Path(__file__).parent.parent  # 从 scripts/ 回到项目根
    manager = SkillManager(project_root)
    
    if len(sys.argv) > 1:
        cmd = sys.argv[1]
        if cmd == "sync":
            manager.sync_all()
            manager.save_index()
            print("✓ All skills synced and index updated")
        elif cmd == "list":
            skills = manager.list_skills()
            print(f"Available skills ({len(skills)}):")
            for skill in skills:
                print(f"  - {skill}")
        elif cmd == "sync-claude":
            if len(sys.argv) > 2:
                manager.sync_to_claude(sys.argv[2])
            else:
                print("Usage: python scripts/sync_skills.py sync-claude <skill_name>")
        elif cmd == "sync-codex":
            if len(sys.argv) > 2:
                manager.sync_to_codex(sys.argv[2])
            else:
                print("Usage: python scripts/sync_skills.py sync-codex <skill_name>")
        else:
            print(f"Unknown command: {cmd}")
    else:
        print("Usage: python scripts/sync_skills.py <sync|list|sync-claude|sync-codex>")
