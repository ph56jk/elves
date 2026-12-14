"""The offline suite must not inherit signing or aliases from a developer's git configuration."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_conftest_hides_a_hostile_global_git_config_from_test_repositories(tmp_path: Path):
    """A nested pytest run starts with global gpgsign enabled, then the copied autouse fixture hides it."""
    hostile_config = tmp_path / "hostile.gitconfig"
    hostile_config.write_text("[commit]\n\tgpgsign = true\n", encoding="utf-8")
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    shutil.copy(REPO_ROOT / "tests" / "conftest.py", case_dir / "conftest.py")
    (case_dir / "test_commit.py").write_text(
        textwrap.dedent(
            '''
            import subprocess


            def test_commit_ignores_machine_global_config(tmp_path):
                repo = tmp_path / "repo"
                repo.mkdir()
                subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
                (repo / "file.txt").write_text("x", encoding="utf-8")
                subprocess.run(["git", "add", "file.txt"], cwd=repo, check=True)
                subprocess.run(
                    ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "init"],
                    cwd=repo,
                    check=True,
                )
            '''
        ),
        encoding="utf-8",
    )

    env = os.environ.copy()
    env["GIT_CONFIG_GLOBAL"] = str(hostile_config)
    env.pop("GIT_CONFIG_NOSYSTEM", None)
    env["HOME"] = str(tmp_path / "home")  # contain gpg if a regression ever reaches it
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "test_commit.py"],
        cwd=case_dir,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
