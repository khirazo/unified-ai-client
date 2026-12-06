#!/usr/bin/env bash
set -euo pipefail

repository_root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
invocation_directory="$PWD"
config_override=""

usage() {
    printf '%s\n' "Usage: $0 [--config PATH]"
}

while (($# > 0)); do
    case "$1" in
        --config)
            if (($# < 2)); then
                usage >&2
                exit 2
            fi
            config_override="$2"
            shift 2
            ;;
        --help|-h)
            usage
            exit 0
            ;;
        *)
            usage >&2
            exit 2
            ;;
    esac
done

config_candidate="${config_override:-${ACPBOX_CONFIG_PATH:-$repository_root/config.yaml}}"
if [[ "$config_candidate" != /* ]]; then
    config_candidate="$invocation_directory/$config_candidate"
fi
if [[ ! -f "$config_candidate" ]]; then
    printf '%s\n' "Configuration file was not found: $config_candidate. Copy config.example.yaml to config.yaml, edit it, or pass --config PATH." >&2
    exit 2
fi
config_path="$(cd "$(dirname "$config_candidate")" && pwd)/$(basename "$config_candidate")"
export ACPBOX_CONFIG_PATH="$config_path"

cd "$repository_root"
if command -v uv >/dev/null 2>&1; then
    printf '%s\n' "Starting LLM via ACP with uv and $config_path"
    exec uv run --locked -- acpbox
fi

python_command=""
if [[ -x "$repository_root/.venv/bin/python" ]]; then
    python_command="$repository_root/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
    python_command="$(command -v python3)"
elif command -v python >/dev/null 2>&1; then
    python_command="$(command -v python)"
else
    printf '%s\n' "uv and .venv are unavailable, and Python 3.11 or newer was not found. Install uv (recommended), or prepare .venv with LLM via ACP and its dependencies." >&2
    exit 2
fi

if ! "$python_command" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'; then
    printf '%s\n' "The selected Python is unsupported. LLM via ACP requires Python 3.11 or newer." >&2
    exit 2
fi
if ! "$python_command" -c 'import acpbox'; then
    printf '%s\n' "LLM via ACP dependencies are unavailable. Install uv (recommended), or prepare .venv with Python 3.11 or newer and install LLM via ACP there." >&2
    exit 2
fi

printf '%s\n' "Starting LLM via ACP with $python_command and $config_path"
exec "$python_command" -m acpbox.main
