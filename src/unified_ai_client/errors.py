"""Errors exposed by Unified AI Client."""


class ClientError(Exception):
    """Base class for client request and lifecycle failures."""


class ConfigurationError(ClientError, ValueError):
    """A client or generation request has invalid configuration."""


class AuthenticationError(ClientError):
    """A provider rejected the supplied authentication credentials."""


class UnsupportedFeatureError(ClientError):
    """A provider or client does not support a requested generation feature."""


class ProviderRefusalError(ClientError):
    """The provider refused to fulfill a generation request."""


class ProviderError(ClientError):
    """A provider returned an invalid response or an unsuccessful status."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class StructuredOutputValidationError(ProviderError):
    """A provider response was not valid JSON matching the requested schema."""

    def __init__(self, issues: tuple[str, ...], *, attempts: int = 1) -> None:
        super().__init__("Structured output did not satisfy the requested JSON Schema.")
        self.issues = issues
        self.attempts = attempts
