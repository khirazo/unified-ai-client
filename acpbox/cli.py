"""Console entrypoint installed as the acpbox script (see pyproject.toml)."""

import warnings


def main() -> None:
    warnings.warn(
        "The acpbox gateway CLI is deprecated in unified-ai-client. "
        "Use the llm-via-acp repository for the standalone gateway.",
        FutureWarning,
        stacklevel=2,
    )
    from acpbox.main import run

    run()
