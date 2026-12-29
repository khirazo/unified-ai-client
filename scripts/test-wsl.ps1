param(
    [switch]$Approved
)

$ErrorActionPreference = "Stop"

if (-not $Approved) {
    throw "WSL test execution requires explicit approval. After approval, rerun with -Approved."
}

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$wsl = Get-Command "wsl.exe" -ErrorAction SilentlyContinue
if (-not $wsl) {
    throw "wsl.exe was not found. Install or enable WSL before running Linux tests."
}

$linuxRepoPath = (& $wsl.Source --exec wslpath -u $repoRoot | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($linuxRepoPath)) {
    throw "Could not translate the repository path into WSL."
}

$linuxCommand = @'
set -euo pipefail
uv_path="$(command -v uv || true)"
if [ -z "$uv_path" ]; then
    echo "Linux uv was not found in the default WSL distribution." >&2
    exit 127
fi
case "$uv_path" in
    *.exe)
        echo "A Windows uv executable was found. Install Linux uv inside WSL and retry." >&2
        exit 127
        ;;
esac
export UV_PROJECT_ENVIRONMENT="$HOME/.cache/uv/venvs/unified-ai-client-wsl"
echo "Linux uv: $uv_path"
echo "WSL project environment: $UV_PROJECT_ENVIRONMENT"
uv sync --locked --extra dev
uv run --locked -- pytest tests/ -v -m "not integration"
'@

& $wsl.Source --cd $linuxRepoPath --exec bash -lc $linuxCommand
exit $LASTEXITCODE
