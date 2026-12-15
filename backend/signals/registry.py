"""Signal provider registry."""

from typing import Type

from .base import SignalProvider
from .orb_signal import ORBSignalProvider


# Global registry of signal providers
_SIGNAL_PROVIDERS: dict[str, Type[SignalProvider]] = {}


def register_signal_provider(signal_type: str, provider_class: Type[SignalProvider]) -> None:
    """Register a signal provider.
    
    Args:
        signal_type: Unique identifier for the signal type
        provider_class: Class implementing SignalProvider
    """
    _SIGNAL_PROVIDERS[signal_type] = provider_class


def get_signal_provider(signal_type: str) -> SignalProvider:
    """Get an instance of a signal provider.
    
    Args:
        signal_type: Type of signal provider to get
    
    Returns:
        Instance of the signal provider
    
    Raises:
        ValueError: If signal type is not registered
    """
    if signal_type not in _SIGNAL_PROVIDERS:
        raise ValueError(f"Unknown signal type: {signal_type}")
    
    return _SIGNAL_PROVIDERS[signal_type]()


def list_signal_types() -> list[str]:
    """Get list of all registered signal types."""
    return list(_SIGNAL_PROVIDERS.keys())


# Register built-in signal providers
register_signal_provider("orb", ORBSignalProvider)