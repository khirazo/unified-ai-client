"""Dependency compatibility contracts."""

import tomllib
from pathlib import Path


def test_acp_sdk_is_pinned_to_tested_version():
    """Installations use the ACP SDK version covered by the transport tests."""
    project = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    assert "agent-client-protocol==0.8.1" in project["project"]["dependencies"]
    requirements = Path("requirements.txt").read_text(encoding="utf-8").splitlines()
    assert "agent-client-protocol==0.8.1" in requirements
