"""Skill management and synchronization for job-agent project."""

import hashlib
import json
import shutil
import sys
from pathlib import Path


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

    def _sync_to(self, skill_name: str, destination_root: Path, label: str) -> None:
        """把单个 skill（目录或平面文件）复制到指定 agent 目录。"""
        # 尝试目录形式（skill_name/SKILL.md）
        skill_dir = self.skills_dir / skill_name
        skill_file = skill_dir / "SKILL.md"

        if skill_file.exists():
            dest_dir = destination_root / skill_name
            if dest_dir.exists():
                shutil.rmtree(dest_dir)
            shutil.copytree(skill_dir, dest_dir)
            print(f"✓ Synced {skill_name}/ to {label}")
            return

        # 尝试平面文件形式（skill_name.md）
        source = self.skills_dir / f"{skill_name}.md"
        dest = destination_root / f"{skill_name}.md"

        if not source.exists():
            raise FileNotFoundError(f"Skill not found: {source} or {skill_file}")

        shutil.copy2(source, dest)
        print(f"✓ Synced {skill_name}.md to {label}")

    def sync_to_claude(self, skill_name: str) -> None:
        """Sync skill from skills/ to .claude/skills/."""
        self._sync_to(skill_name, self.claude_skills_dir, ".claude/skills/")

    def sync_to_codex(self, skill_name: str) -> None:
        """Sync skill from skills/ to .agents/skills/."""
        self._sync_to(skill_name, self.codex_skills_dir, ".agents/skills/")

    def sync_all(self) -> None:
        """Sync all skills to both agent directories."""
        self.ensure_directories()
        
        if not self.skills_dir.exists():
            print(f"No skills directory found at {self.skills_dir}")
            return

        # 同步平面文件形式的 skill
        for skill_file in self.skills_dir.glob("*.md"):
            skill_name = skill_file.stem
            if skill_name in ("AGENTS", "CLAUDE"):
                continue
            try:
                self.sync_to_claude(skill_name)
                self.sync_to_codex(skill_name)
            except Exception as e:
                print(f"✗ Failed to sync {skill_name}: {e}")
        
        # 同步目录形式的 skill（包含 SKILL.md 的目录）
        for skill_dir in self.skills_dir.iterdir():
            if not skill_dir.is_dir():
                continue
            if skill_dir.name.startswith("."):
                continue
            skill_file = skill_dir / "SKILL.md"
            if skill_file.exists():
                skill_name = skill_dir.name
                try:
                    self.sync_to_claude(skill_name)
                    self.sync_to_codex(skill_name)
                except Exception as e:
                    print(f"✗ Failed to sync {skill_name}/: {e}")

    def list_skills(self) -> list[str]:
        """List all available skills."""
        if not self.skills_dir.exists():
            return []
        
        skills = []
        
        # 列出平面文件形式的 skill
        for f in self.skills_dir.glob("*.md"):
            if f.stem not in ("AGENTS", "CLAUDE"):
                skills.append(f.stem)
        
        # 列出目录形式的 skill（包含 SKILL.md 的目录）
        for d in self.skills_dir.iterdir():
            if d.is_dir() and not d.name.startswith("."):
                if (d / "SKILL.md").exists():
                    skills.append(d.name)
        
        return skills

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

    @staticmethod
    def _iter_relative_files(root: Path) -> list[Path]:
        """列出目录内普通文件的相对路径，跳过 Python 字节码缓存。"""
        if not root.exists():
            return []
        relative_files = []
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            relative = path.relative_to(root)
            if "__pycache__" in relative.parts or relative.suffix in (".pyc", ".pyo"):
                continue
            relative_files.append(relative)
        return sorted(relative_files)

    def _hash_tree(self, root: Path) -> dict[str, str]:
        """返回目录内相对路径到文件内容 SHA-256 的只读映射。"""
        return {
            relative.as_posix(): hashlib.sha256(
                (root / relative).read_bytes()
            ).hexdigest()
            for relative in self._iter_relative_files(root)
        }

    def check_consistency(self) -> dict:
        """只读比较 skills/ 源与两个 agent 镜像，返回缺失、多余及内容不一致文件。"""
        source_hashes = self._hash_tree(self.skills_dir)
        differences: dict[str, dict[str, list[str]]] = {}
        for label, mirror_root in (
            (".claude/skills/", self.claude_skills_dir),
            (".agents/skills/", self.codex_skills_dir),
        ):
            mirror_hashes = self._hash_tree(mirror_root)
            source_paths = set(source_hashes)
            mirror_paths = set(mirror_hashes)
            differences[label] = {
                "missing": sorted(source_paths - mirror_paths),
                "extra": sorted(mirror_paths - source_paths),
                "modified": sorted(
                    path
                    for path in source_paths & mirror_paths
                    if source_hashes[path] != mirror_hashes[path]
                ),
            }
        consistent = not any(
            paths
            for bucket in differences.values()
            for paths in bucket.values()
        )
        return {
            "consistent": consistent,
            "source_file_count": len(source_hashes),
            "differences": differences,
        }

    def print_check_report(self, result: dict) -> None:
        """输出 --check 的一致性结果与差异文件清单。"""
        if result["consistent"]:
            print(
                f"✓ skills/, .claude/skills/, and .agents/skills/ are consistent "
                f"({result['source_file_count']} files)"
            )
            return
        print("✗ Skill copies differ from skills/ source:")
        for label, bucket in result["differences"].items():
            for relative_path in bucket["missing"]:
                print(f"  - {label}{relative_path}: missing in mirror")
            for relative_path in bucket["extra"]:
                print(f"  - {label}{relative_path}: extra in mirror")
            for relative_path in bucket["modified"]:
                print(f"  - {label}{relative_path}: content differs")


def main(argv: list[str] | None = None, project_root: Path | None = None) -> int:
    """执行 sync_skills 命令行入口并返回进程退出码。"""
    args = list(sys.argv[1:] if argv is None else argv)
    manager = SkillManager(
        Path(__file__).parent.parent if project_root is None else Path(project_root)
    )

    if not args:
        print("Usage: python scripts/sync_skills.py <sync|list|sync-claude|sync-codex|--check>")
        return 0

    cmd = args[0]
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
        if len(args) > 1:
            manager.sync_to_claude(args[1])
        else:
            print("Usage: python scripts/sync_skills.py sync-claude <skill_name>")
    elif cmd == "sync-codex":
        if len(args) > 1:
            manager.sync_to_codex(args[1])
        else:
            print("Usage: python scripts/sync_skills.py sync-codex <skill_name>")
    elif cmd == "--check":
        result = manager.check_consistency()
        manager.print_check_report(result)
        return 0 if result["consistent"] else 1
    else:
        print(f"Unknown command: {cmd}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
