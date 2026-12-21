"""Dependency compatibility contracts."""

import tomllib
from pathlib import Path


def test_acp_sdk_is_pinned_to_tested_version():
    """Installations use the ACP SDK version covered by the transport tests."""
    project = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    assert "agent-client-protocol==0.8.1" in project["project"]["dependencies"]
    requirements = Path("requirements.txt").read_text(encoding="utf-8").splitlines()
    assert "agent-client-protocol==0.8.1" in requirements


def test_requirements_mirror_project_runtime_dependencies():
    """Installing the runtime requirements includes every declared project dependency."""
    project = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    requirements = {
        line.strip() for line in Path("requirements.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    assert set(project["project"]["dependencies"]) == requirements
