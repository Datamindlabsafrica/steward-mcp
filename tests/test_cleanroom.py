"""Clean-room isolation and leak guard for public release.

Mechanically proves two invariants before publishing:
  1. Zero machine-local home paths or credential/secret patterns exist anywhere in steward-mcp/.
  2. Running the CLI with HOME pointed at an empty temp dir performs zero steward writes outside the workspace.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = str(PACKAGE_ROOT / "src")

# Generic machine-local path & secret patterns (no private literals in public tests)
FORBIDDEN_PATTERNS = [
    re.compile(r"/Users/[A-Za-z0-9._-]+/"),
    re.compile(r"/home/[A-Za-z0-9._-]+/"),
    re.compile(r"C:\\\\Users\\\\[A-Za-z0-9._-]+\\\\"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"AIza[0-9A-Za-z_-]{30,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----"),
]


class TestCleanRoom(unittest.TestCase):
    def test_zero_local_paths_or_secrets_in_tree(self) -> None:
        violations: list[str] = []
        skip_dirs = {
            ".git", "__pycache__", ".pytest_cache", "build", "dist", ".steward",
            # virtualenvs are not project source, and their dist-info contains
            # absolute machine paths that would otherwise fail this guard
            ".venv", "venv", ".tox", ".mypy_cache", ".ruff_cache",
        }
        for path in PACKAGE_ROOT.rglob("*"):
            if not path.is_file():
                continue
            if any(part in skip_dirs or part.endswith(".egg-info") for part in path.parts):
                continue
            if path.resolve() == Path(__file__).resolve():
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            rel = path.relative_to(PACKAGE_ROOT)
            for pat in FORBIDDEN_PATTERNS:
                if pat.search(text):
                    violations.append(f"{rel}: matched forbidden pattern {pat.pattern}")

        self.assertEqual(violations, [], "Clean-room leak guard failed:\n" + "\n".join(violations))

    def test_runs_cold_with_isolated_empty_home(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            isolated_home = tmp_path / "empty_home"
            isolated_home.mkdir()
            work_dir = tmp_path / "workspace"
            work_dir.mkdir()

            env = {
                "PATH": os.environ.get("PATH", ""),
                "HOME": str(isolated_home),
                "PYTHONPATH": SRC_DIR,
            }

            init_run = subprocess.run(
                [sys.executable, "-m", "steward_mcp", "init"],
                cwd=str(work_dir),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(init_run.returncode, 0, init_run.stderr)

            verify_run = subprocess.run(
                [sys.executable, "-m", "steward_mcp", "verify"],
                cwd=str(work_dir),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(verify_run.returncode, 0, verify_run.stderr)

            # Confirm nothing steward-related was written into isolated_home (macOS Python may touch ~/Library)
            home_entries = {p.name for p in isolated_home.iterdir()}
            self.assertTrue(home_entries.issubset({"Library"}), f"Unexpected writes in HOME: {home_entries}")
            self.assertTrue((work_dir / ".steward" / "default" / "active_state.json").is_file())
            self.assertTrue((work_dir / ".steward" / "default" / "ANCHOR.md").is_file())


if __name__ == "__main__":
    unittest.main()
