"""Abstract base class for signal providers."""

from abc import ABC, abstractmethod
from typing import Any


class SignalProvider(ABC):
    """Abstract base class for generating trading signals.
    
    Signal providers generate entry/exit signals based on market data
    and strategy parameters.
    """

    @abstractmethod
    def generate_signal(
        self,
        market_data: dict[str, Any],
        params: dict[str, Any],
    ) -> dict[str, Any]:
        """Generate a trading signal.
        
        Args:
            market_data: Current market data (price, volume, indicators)
            params: Strategy parameters
        
        Returns:
            Signal dictionary with keys:
                - signal: "long", "short", or "none"
                - strength: Signal strength (0-1)
                - reason: Human-readable reason
        """
        pass

    @abstractmethod
    def get_required_params(self) -> list[str]:
        """Get list of required parameter names for this signal provider."""
        pass

    @abstractmethod
    def validate_params(self, params: dict[str, Any]) -> tuple[bool, list[str]]:
        """Validate parameters for this signal provider.
        
        Returns:
            Tuple of (is_valid, list_of_errors)
        """
        pass