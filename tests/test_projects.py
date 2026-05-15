"""Tests for multi-project support."""

from __future__ import annotations

import os
import textwrap
from pathlib import Path

import pytest
import yaml

from looper.configure import list_projects, project_config_path


@pytest.fixture
def looper_dir(tmp_path, monkeypatch):
    """Create a temporary .looper directory and chdir into its parent."""
    monkeypatch.chdir(tmp_path)
    looper = tmp_path / ".looper"
    looper.mkdir()
    return looper


def _write_project(looper_dir: Path, name: str, config: dict) -> Path:
    project_dir = looper_dir / "projects" / name
    project_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = project_dir / "config.yaml"
    cfg_path.write_text(yaml.dump(config, default_flow_style=False))
    return cfg_path


class TestListProjects:
    def test_no_projects_dir(self, looper_dir):
        assert list_projects() == []

    def test_empty_projects_dir(self, looper_dir):
        (looper_dir / "projects").mkdir()
        assert list_projects() == []

    def test_discovers_projects(self, looper_dir):
        _write_project(looper_dir, "alpha", {
            "loop": {"max_iterations": 10},
            "agents": [
                {"name": "linter", "prompt": "lint"},
                {"name": "fixer", "prompt": "fix"},
            ],
        })
        _write_project(looper_dir, "beta", {
            "agents": [{"name": "doc-writer", "prompt": "write docs"}],
        })

        projects = list_projects()
        assert len(projects) == 2

        names = [p["name"] for p in projects]
        assert "alpha" in names
        assert "beta" in names

        alpha = next(p for p in projects if p["name"] == "alpha")
        assert alpha["agents"] == ["linter", "fixer"]
        assert alpha["loop"]["max_iterations"] == 10

    def test_skips_dirs_without_config(self, looper_dir):
        projects_dir = looper_dir / "projects"
        (projects_dir / "no-config").mkdir(parents=True)
        _write_project(looper_dir, "valid", {
            "agents": [{"name": "a", "prompt": "do stuff"}],
        })

        projects = list_projects()
        assert len(projects) == 1
        assert projects[0]["name"] == "valid"

    def test_skips_files_in_projects_dir(self, looper_dir):
        projects_dir = looper_dir / "projects"
        projects_dir.mkdir()
        (projects_dir / "not-a-dir.txt").write_text("hello")
        assert list_projects() == []

    def test_sorted_alphabetically(self, looper_dir):
        for name in ["charlie", "alpha", "bravo"]:
            _write_project(looper_dir, name, {
                "agents": [{"name": "a", "prompt": "p"}],
            })

        names = [p["name"] for p in list_projects()]
        assert names == ["alpha", "bravo", "charlie"]


class TestProjectConfigPath:
    def test_returns_correct_path(self):
        path = project_config_path("my-project")
        assert path == ".looper/projects/my-project/config.yaml"

    def test_handles_nested_name(self):
        path = project_config_path("deep/nested")
        assert path == ".looper/projects/deep/nested/config.yaml"
