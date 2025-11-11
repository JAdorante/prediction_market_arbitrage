"""
Fee Calculator Service

Handles fee calculations for both Kalshi (price-dependent) and Polymarket (gas estimates).
Implements Kalshi's October 2025 fee schedule with special market handling.
"""

import json
import math
from pathlib import Path
from typing import Dict, Any, Optional

from utils.logger import get_logger
from utils.config_loader import get_config


class KalshiFeeCalculator:
    """
    Calculates fees for Kalshi trades based on October 2025 fee schedule.
    
    Fee formula: ceil(multiplier × quantity × price × (1 - price))
    """
    
    def __init__(self, fee_table_path: Optional[str] = None):
        self.logger = get_logger("fees.kalshi")
        
        # Load fee table
        if not fee_table_path:
            fee_table_path = get_config("fees.kalshi_fee_table_path", "data/kalshi_fees.json")
        
        self.fee_table = self._load_fee_table(fee_table_path)
        
        # Extract config
        self.default_taker_multiplier = self.fee_table.get("default_taker_fee_multiplier", 0.07)
        self.default_maker_multiplier = self.fee_table.get("default_maker_fee_multiplier", 0.0175)
        self.special_markets = self.fee_table.get("special_markets", {})
        self.maker_fee_markets = set(self.fee_table.get("maker_fee_markets", []))
        
        self.logger.info(f"Loaded Kalshi fee schedule (effective: {self.fee_table.get('effective_date')})")
    
    def _load_fee_table(self, path: str) -> Dict[str, Any]:
        """Load fee table from JSON file."""
        try:
            fee_path = Path(path)
            if not fee_path.exists():
                self.logger.warning(f"Fee table not found at {path}, using defaults")
                return {}
            
            with open(fee_path, 'r') as f:
                return json.load(f)
        
        except Exception as e:
            self.logger.error(f"Failed to load fee table: {e}")
            return {}
    
    def _get_ticker_prefix(self, ticker: str) -> str:
        """Extract prefix from ticker (e.g., 'INX-25DEC31' -> 'INX')."""
        if '-' in ticker:
            return ticker.split('-')[0]
        return ticker
    
    def _get_fee_multiplier(self, ticker: str, is_maker: bool = False) -> float:
        """
        Determine the appropriate fee multiplier for a given ticker.
        
        Args:
            ticker: Market ticker
            is_maker: Whether this is a maker order
            
        Returns:
            Fee multiplier
        """
        prefix = self._get_ticker_prefix(ticker)
        
        # Check if ticker matches special market
        if prefix in self.special_markets:
            if is_maker:
                return self.special_markets[prefix].get("maker_fee_multiplier", self.default_maker_multiplier)
            else:
                return self.special_markets[prefix].get("taker_fee_multiplier", self.default_taker_multiplier)
        
        # Use default multipliers
        if is_maker:
            return self.default_maker_multiplier
        else:
            return self.default_taker_multiplier
    
    def calculate_taker_fee(self, ticker: str, price: float, quantity: int) -> float:
        """
        Calculate taker fee for a Kalshi trade.
        
        Args:
            ticker: Market ticker
            price: Trade price (0 to 1)
            quantity: Number of contracts
            
        Returns:
            Fee in dollars
        """
        # Validate inputs
        if not 0 <= price <= 1:
            self.logger.warning(f"Invalid price {price}, must be between 0 and 1")
            price = max(0, min(1, price))
        
        if quantity <= 0:
            return 0.0
        
        # Get multiplier
        multiplier = self._get_fee_multiplier(ticker, is_maker=False)
        
        # Apply formula: ceil(multiplier × quantity × price × (1 - price))
        fee = multiplier * quantity * price * (1 - price)
        # Round up to nearest cent: multiply by 100, ceil, then divide by 100
        fee_rounded = math.ceil(fee * 100) / 100
        
        self.logger.debug(
            f"Taker fee for {ticker}: {quantity} @ ${price:.2f} = ${fee_rounded:.2f} "
            f"(multiplier: {multiplier})"
        )
        
        return fee_rounded
    
    def calculate_maker_fee(self, ticker: str, price: float, quantity: int) -> float:
        """
        Calculate maker fee for a Kalshi trade.
        
        Args:
            ticker: Market ticker
            price: Trade price (0 to 1)
            quantity: Number of contracts
            
        Returns:
            Fee in dollars (0 if no maker fee for this market)
        """
        prefix = self._get_ticker_prefix(ticker)
        
        # Check if this market charges maker fees
        if prefix not in self.maker_fee_markets:
            return 0.0
        
        # Validate inputs
        if not 0 <= price <= 1:
            price = max(0, min(1, price))
        
        if quantity <= 0:
            return 0.0
        
        # Get multiplier
        multiplier = self._get_fee_multiplier(ticker, is_maker=True)
        
        # Apply formula
        fee = multiplier * quantity * price * (1 - price)
        # Round up to nearest cent: multiply by 100, ceil, then divide by 100
        fee_rounded = math.ceil(fee * 100) / 100
        
        self.logger.debug(
            f"Maker fee for {ticker}: {quantity} @ ${price:.2f} = ${fee_rounded:.2f}"
        )
        
        return fee_rounded
    
    def estimate_total_fee(
        self,
        ticker: str,
        price: float,
        quantity: int,
        is_maker: bool = False
    ) -> float:
        """
        Estimate total fee for a trade.
        
        Args:
            ticker: Market ticker
            price: Trade price (0 to 1)
            quantity: Number of contracts
            is_maker: Whether this is a maker order
            
        Returns:
            Total fee in dollars
        """
        if is_maker:
            return self.calculate_maker_fee(ticker, price, quantity)
        else:
            return self.calculate_taker_fee(ticker, price, quantity)
    
    def get_fee_info(self, ticker: str) -> Dict[str, Any]:
        """
        Get fee information for a specific ticker.
        
        Args:
            ticker: Market ticker
            
        Returns:
            Dict with fee multipliers and info
        """
        prefix = self._get_ticker_prefix(ticker)
        
        info = {
            "ticker": ticker,
            "prefix": prefix,
            "taker_multiplier": self._get_fee_multiplier(ticker, is_maker=False),
            "maker_multiplier": self._get_fee_multiplier(ticker, is_maker=True),
            "has_maker_fees": prefix in self.maker_fee_markets,
            "is_special_market": prefix in self.special_markets
        }
        
        if prefix in self.special_markets:
            info["special_market_info"] = self.special_markets[prefix]
        
        return info


def calculate_polymarket_fees(quantity: int) -> float:
    """
    Calculate estimated fees for Polymarket trades.
    
    Currently Polymarket has no trading fees, only gas costs.
    
    Args:
        quantity: Number of contracts (not used currently)
        
    Returns:
        Estimated gas cost in dollars
    """
    # Get gas estimate from config
    gas_estimate = get_config("fees.polymarket_gas_estimate", 0.50)
    
    # For now, return flat gas estimate
    # In the future, this could be dynamic based on network conditions
    return gas_estimate


def calculate_cross_venue_fees(
    venue_a: str,
    ticker_a: str,
    price_a: float,
    quantity_a: int,
    venue_b: str,
    ticker_b: str,
    price_b: float,
    quantity_b: int,
    is_maker_a: bool = False,
    is_maker_b: bool = False,
    kalshi_fee_calculator: Optional[KalshiFeeCalculator] = None
) -> Dict[str, float]:
    """
    Calculate total fees for a cross-venue arbitrage trade.
    
    Args:
        venue_a: First venue name (polymarket or kalshi)
        ticker_a: First market ticker
        price_a: First trade price
        quantity_a: First trade quantity
        venue_b: Second venue name
        ticker_b: Second market ticker
        price_b: Second trade price
        quantity_b: Second trade quantity
        is_maker_a: Whether first leg is maker order
        is_maker_b: Whether second leg is maker order
        kalshi_fee_calculator: Optional injected KalshiFeeCalculator instance (reused for efficiency)
        
    Returns:
        Dict with fee breakdown
    """
    logger = get_logger("fees")
    
    # Create calculator if not injected (for backwards compatibility)
    if kalshi_fee_calculator is None:
        kalshi_fee_calculator = KalshiFeeCalculator()
    
    fee_a = 0.0
    fee_b = 0.0
    
    # Calculate fee for venue A
    if venue_a.lower() == "polymarket":
        fee_a = calculate_polymarket_fees(quantity_a)
    elif venue_a.lower() == "kalshi":
        fee_a = kalshi_fee_calculator.estimate_total_fee(ticker_a, price_a, quantity_a, is_maker_a)
    
    # Calculate fee for venue B
    if venue_b.lower() == "polymarket":
        fee_b = calculate_polymarket_fees(quantity_b)
    elif venue_b.lower() == "kalshi":
        fee_b = kalshi_fee_calculator.estimate_total_fee(ticker_b, price_b, quantity_b, is_maker_b)
    
    total_fee = fee_a + fee_b
    
    logger.debug(
        f"Cross-venue fees: {venue_a} ${fee_a:.2f} + {venue_b} ${fee_b:.2f} = ${total_fee:.2f}"
    )
    
    return {
        "fee_a": fee_a,
        "fee_b": fee_b,
        "total_fee": total_fee,
        "venue_a": venue_a,
        "venue_b": venue_b
    }

