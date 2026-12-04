"""Legacy Event Bridge: durable bidirectional integration without native APIs."""

__version__ = "3.3.0"

from .config import AppConfig, load_config
from .models import BridgeEvent, Observation
from .sdk import AsyncLegacyBridgeClient, BridgeAPIError, LegacyBridgeClient

__all__ = [
    "AppConfig", "AsyncLegacyBridgeClient", "BridgeAPIError", "BridgeEvent",
    "LegacyBridgeClient", "Observation", "load_config",
]
