"""Behavior of the Windows desktop shortcut creator."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows shortcuts require COM")


def test_shortcut_creation_and_replacement_confirmation(tmp_path: Path):
    """Create a usable shortcut and preserve it when replacement is declined."""
    creator = ROOT / "create-shortcut.ps1"
    command = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
               str(creator), "-DesktopPath", str(tmp_path)]
    result = subprocess.run(command, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    shortcut = tmp_path / "LLM via ACP.lnk"
    assert shortcut.is_file()
    inspect = (
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:SHORTCUT_TEST_PATH); "
        "@{target=$s.TargetPath; arguments=$s.Arguments; working=$s.WorkingDirectory} "
        "| ConvertTo-Json -Compress"
    )
    result = subprocess.run(["powershell.exe", "-NoProfile", "-Command", inspect],
                            env={**os.environ, "SHORTCUT_TEST_PATH": str(shortcut)},
                            capture_output=True, text=True, timeout=15, check=True)
    details = json.loads(result.stdout)
    assert details["target"].lower().endswith("powershell.exe")
    assert f'"{ROOT / "llm-via-acp.ps1"}"' in details["arguments"]
    assert details["working"].lower() == str(ROOT).lower()
    before = shortcut.read_bytes()
    result = subprocess.run(command, input="n\n", capture_output=True, text=True, timeout=15)
    assert result.returncode == 0
    assert shortcut.read_bytes() == before
    assert "Cancelled" in result.stdout
