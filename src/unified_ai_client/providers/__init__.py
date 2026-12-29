"""Provider adapters for Unified AI Client."""

from unified_ai_client.providers.acp import (
    AcpAuthenticationError,
    AcpCapabilityAvailability,
    AcpConfigurationError,
    AcpClient,
    AcpDiscovery,
    AcpDiscoverySource,
    AcpErrorCode,
    AcpOption,
    AcpPermissionDecision,
    AcpPermissionObserver,
    AcpPermissionOutcome,
    AcpPermissionPolicy,
    AcpProviderError,
    AcpSessionUpdate,
    AcpSessionUpdateObserver,
    AcpSelector,
    AcpWorker,
    AcpWorkerDisposition,
    AcpUnsupportedFeatureError,
)
from unified_ai_client.providers.openai_compatible import OpenAICompatibleClient, OpenAICompatibleModel
from unified_ai_client.providers.siwc import SIWCModel, SIWCResponsesClient
from unified_ai_client.providers.siwc_auth import Credentials, SIWCAuthenticator

__all__ = [
    "AcpAuthenticationError",
    "AcpCapabilityAvailability",
    "AcpConfigurationError",
    "AcpClient",
    "AcpDiscovery",
    "AcpDiscoverySource",
    "AcpErrorCode",
    "AcpOption",
    "AcpPermissionDecision",
    "AcpPermissionObserver",
    "AcpPermissionOutcome",
    "AcpPermissionPolicy",
    "AcpProviderError",
    "AcpSessionUpdate",
    "AcpSessionUpdateObserver",
    "AcpSelector",
    "AcpWorker",
    "AcpWorkerDisposition",
    "AcpUnsupportedFeatureError",
    "Credentials",
    "OpenAICompatibleClient",
    "OpenAICompatibleModel",
    "SIWCAuthenticator",
    "SIWCModel",
    "SIWCResponsesClient",
]
