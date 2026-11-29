"""Contracts for the host startup wrappers."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_host_launchers_prefer_locked_uv_and_preserve_safe_fallbacks():
    """Both host wrappers use locked uv before existing environments."""
    powershell = (ROOT / "acpbox.ps1").read_text(encoding="utf-8")
    shell = (ROOT / "acpbox.sh").read_text(encoding="utf-8")

    assert (ROOT / "uv.lock").is_file()
    assert "& $uv.Source run --locked -- acpbox" in powershell
    assert "uv run --locked -- acpbox" in shell
    assert ".venv" in powershell
    assert ".venv" in shell
    assert "pip install" not in powershell
    assert "pip install" not in shell


def test_host_launchers_pass_an_absolute_config_path_through_environment():
    """Wrappers set ACPBOX_CONFIG_PATH before entering the checkout root."""
    powershell = (ROOT / "acpbox.ps1").read_text(encoding="utf-8")
    shell = (ROOT / "acpbox.sh").read_text(encoding="utf-8")

    assert "ACPBOX_CONFIG_PATH" in powershell
    assert "[System.IO.Path]::GetFullPath" in powershell
    assert "ACPBOX_CONFIG_PATH" in shell
    assert "cd \"`$repository_root\"".replace("`$", "$") in shell
