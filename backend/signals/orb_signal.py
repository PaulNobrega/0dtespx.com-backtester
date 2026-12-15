"""Opening Range Breakout (ORB) signal provider."""

from typing import Any

from .base import SignalProvider


class ORBSignalProvider(SignalProvider):
    """Signal provider for Opening Range Breakout strategies.
    
    Generates signals when price breaks above/below the opening range
    after a specified number of candles.
    """

    def generate_signal(
        self,
        market_data: dict[str, Any],
        params: dict[str, Any],
    ) -> dict[str, Any]:
        """Generate ORB signal.
        
        Args:
            market_data: Must contain:
                - current_price: Current SPX price
                - range_high: High of opening range
                - range_low: Low of opening range
                - candles_completed: Number of candles in range period
            params: Strategy parameters including:
                - CONFIRMATION_CANDLES: Candles to confirm range
                - PADDING_PCT: Entry padding percentage
        
        Returns:
            Signal dictionary
        """
        current_price = market_data.get("current_price", 0)
        range_high = market_data.get("range_high", 0)
        range_low = market_data.get("range_low", float("inf"))
        candles_completed = market_data.get("candles_completed", 0)
        
        confirmation_candles = params.get("CONFIRMATION_CANDLES", 1)
        padding_pct = params.get("PADDING_PCT", 0.001)
        
        # Check if range is complete
        if candles_completed < confirmation_candles:
            return {
                "signal": "none",
                "strength": 0.0,
                "reason": f"Range incomplete ({candles_completed}/{confirmation_candles} candles)",
            }
        
        # Calculate breakout levels with padding
        padding = padding_pct * current_price
        breakout_long = range_high + padding
        breakout_short = range_low - padding
        
        # Check for breakout
        if current_price > breakout_long:
            return {
                "signal": "long",
                "strength": min(1.0, (current_price - breakout_long) / padding),
                "reason": f"Broke above range high {range_high:.2f} + padding",
            }
        
        if current_price < breakout_short:
            return {
                "signal": "short",
                "strength": min(1.0, (breakout_short - current_price) / padding),
                "reason": f"Broke below range low {range_low:.2f} - padding",
            }
        
        return {
            "signal": "none",
            "strength": 0.0,
            "reason": "No breakout detected",
        }

    def get_required_params(self) -> list[str]:
        """Get required parameters for ORB signal."""
        return ["CONFIRMATION_CANDLES"]

    def validate_params(self, params: dict[str, Any]) -> tuple[bool, list[str]]:
        """Validate ORB parameters."""
        errors = []
        
        if "CONFIRMATION_CANDLES" not in params:
            errors.append("CONFIRMATION_CANDLES is required")
        else:
            candles = params["CONFIRMATION_CANDLES"]
            if not isinstance(candles, int) or candles < 0:
                errors.append("CONFIRMATION_CANDLES must be a non-negative integer")
        
        return len(errors) == 0, errors