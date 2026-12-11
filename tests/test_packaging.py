"""Offline tests for packaging, wheel assets, and one-line ``uvx`` / ``uv tool install`` support."""

from __future__ import annotations

import importlib.resources
import shutil
import subprocess
import tomllib
import zipfile
from pathlib import Path

from typer.testing import CliRunner

import elves
from elves.cli import app

ROOT = Path(__file__).resolve().parents[1]
REPO_SLUG_URL = "https://github.com/ph56jk/elves"
EXPECTED_PROMPTS = ("elf_work.md", "qa_elf.md", "santa_integrate.md", "santa_plan.md")


def test_pyproject_declares_cli_entrypoint_urls_and_wheel_artifacts():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = data["project"]
    assert project["name"] == "elves"
    assert project["version"] == elves.__version__
    assert project["scripts"] == {"elves": "elves.cli:app"}
    assert project["urls"]["Homepage"] == REPO_SLUG_URL
    assert project["urls"]["Repository"] == REPO_SLUG_URL
    assert project["urls"]["Issues"] == f"{REPO_SLUG_URL}/issues"

    wheel = data["tool"]["hatch"]["build"]["targets"]["wheel"]
    assert wheel["packages"] == ["elves"]
    assert "elves/prompts/*.md" in wheel["artifacts"]


def test_package_data_prompts_are_importable_and_version_works():
    prompts_root = importlib.resources.files("elves").joinpath("prompts")
    for name in EXPECTED_PROMPTS:
        assert prompts_root.joinpath(name).is_file()

    runner = CliRunner()
    version_res = runner.invoke(app, ["--version"])
    assert version_res.exit_code == 0
    assert elves.__version__ in version_res.output

    help_res = runner.invoke(app, ["--help"])
    assert help_res.exit_code == 0
    assert "elves" in help_res.output.lower()


def test_docs_include_one_line_uvx_and_env_file_guidance():
    for rel in ("README.md", "docs/CLI.md"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert f"uvx --from git+{REPO_SLUG_URL} elves --help" in text
        assert f"uv tool install git+{REPO_SLUG_URL}" in text
        assert "--env-file" in text


def test_built_wheel_includes_prompts_and_console_script(tmp_path):
    uv = shutil.which("uv")
    assert uv is not None
    proc = subprocess.run(
        [uv, "build", "--wheel", "--offline", "--out-dir", str(tmp_path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    wheels = list(tmp_path.glob("elves-*.whl"))
    assert len(wheels) == 1

    with zipfile.ZipFile(wheels[0]) as zf:
        names = set(zf.namelist())
        assert "elves/__init__.py" in names
        assert "elves/cli.py" in names
        for prompt_name in EXPECTED_PROMPTS:
            assert f"elves/prompts/{prompt_name}" in names

        dist_info = f"elves-{elves.__version__}.dist-info"
        entry_points = zf.read(f"{dist_info}/entry_points.txt").decode("utf-8")
        assert "[console_scripts]" in entry_points
        assert "elves = elves.cli:app" in entry_points

        metadata = zf.read(f"{dist_info}/METADATA").decode("utf-8")
        assert f"Project-URL: Homepage, {REPO_SLUG_URL}" in metadata
        assert f"Project-URL: Repository, {REPO_SLUG_URL}" in metadata
