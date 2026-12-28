"""Public models and client errors for Unified AI Client."""

from unified_ai_client.errors import (
    AuthenticationError,
    ClientError,
    ConfigurationError,
    ProviderError,
    ProviderRefusalError,
    StructuredOutputValidationError,
    UnsupportedFeatureError,
)
from unified_ai_client.models import (
    GenerationCompleted,
    GenerationRequest,
    GenerationResponse,
    JsonSchemaFormat,
    Message,
    ToolCall,
    ToolDefinition,
    TextCompletionRequest,
    TextDelta,
)

__all__ = [
    "AuthenticationError",
    "ClientError",
    "ConfigurationError",
    "GenerationCompleted",
    "GenerationRequest",
    "GenerationResponse",
    "JsonSchemaFormat",
    "Message",
    "ProviderError",
    "ProviderRefusalError",
    "StructuredOutputValidationError",
    "ToolCall",
    "ToolDefinition",
    "TextCompletionRequest",
    "TextDelta",
    "UnsupportedFeatureError",
]
