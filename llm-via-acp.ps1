[CmdletBinding()]
param(
    [string]$ConfigPath
)

$ErrorActionPreference = "Stop"

$repositoryRoot = $PSScriptRoot
$invocationDirectory = (Get-Location).Path
$minimumPythonVersion = [Version]"3.11"

function Get-PythonVersion {
    param([string]$Executable, [string[]]$Arguments = @())

    $version = & $Executable @Arguments -c "import sys; print('.'.join(map(str, sys.version_info[:3])))"
    if ($LASTEXITCODE -ne 0) {
        return $null
    }
    return [Version]($version | Select-Object -First 1)
}

function Assert-SupportedPython {
    param([Version]$Version, [string]$Description)

    if ($Version -lt $minimumPythonVersion) {
        throw "$Description uses Python $Version. LLM via ACP requires Python $minimumPythonVersion or newer."
    }
}

function Get-PreparedPython {
    $python = Get-Command -Name "python" -ErrorAction SilentlyContinue
    if ($null -eq $python) {
        throw "uv and .venv are unavailable, and Python 3.11 or newer was not found. Install uv (recommended), or prepare .venv with LLM via ACP and its dependencies."
    }

    $version = Get-PythonVersion -Executable $python.Source
    if ($null -eq $version) {
        throw "The Python command is not usable. Install uv (recommended), or prepare .venv with LLM via ACP and its dependencies."
    }
    Assert-SupportedPython -Version $version -Description "The Python command"
    return $python.Source
}

if ($PSBoundParameters.ContainsKey("ConfigPath")) {
    $configCandidate = $ConfigPath
} elseif (-not [string]::IsNullOrWhiteSpace($env:ACPBOX_CONFIG_PATH)) {
    $configCandidate = $env:ACPBOX_CONFIG_PATH
} else {
    $configCandidate = Join-Path $repositoryRoot "config.yaml"
}

if (-not [System.IO.Path]::IsPathRooted($configCandidate)) {
    $configCandidate = Join-Path $invocationDirectory $configCandidate
}
$configPath = [System.IO.Path]::GetFullPath($configCandidate)
if (-not (Test-Path -LiteralPath $configPath -PathType Leaf)) {
    throw "Configuration file was not found: $configPath. Copy config.example.yaml to config.yaml, edit it, or pass -ConfigPath."
}

$env:ACPBOX_CONFIG_PATH = $configPath
$exitCode = 1
Push-Location $repositoryRoot
try {
    $uv = Get-Command -Name "uv" -ErrorAction SilentlyContinue
    if ($null -ne $uv) {
        Write-Host "Starting LLM via ACP with uv and $configPath"
        & $uv.Source run --locked -- acpbox
        $exitCode = $LASTEXITCODE
    } else {
        $venvPython = Join-Path $repositoryRoot ".venv\Scripts\python.exe"
        if (Test-Path -LiteralPath $venvPython -PathType Leaf) {
            $version = Get-PythonVersion -Executable $venvPython
            if ($null -eq $version) {
                throw "The existing virtual environment is not usable: $venvPython. Install uv or recreate .venv."
            }
            Assert-SupportedPython -Version $version -Description "The existing virtual environment"
            $python = $venvPython
        } else {
            $python = Get-PreparedPython
        }

        & $python -c "import acpbox"
        if ($LASTEXITCODE -ne 0) {
            throw "LLM via ACP dependencies are unavailable. Install uv (recommended), or prepare .venv with Python 3.11 or newer and install LLM via ACP there."
        }

        Write-Host "Starting LLM via ACP with $python and $configPath"
        & $python -m acpbox.main
        $exitCode = $LASTEXITCODE
    }
} finally {
    Pop-Location
}

exit $exitCode
