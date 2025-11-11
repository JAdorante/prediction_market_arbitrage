"""
Arbitrage Engine

Detects and ranks arbitrage opportunities across matched market pairs.
Implements fee-aware edge calculation with slippage estimation.
"""

import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional, Dict, Tuple

from models.matched_pair import MatchedPair
from models.order_book import OrderBook
from services.fee_calculator import KalshiFeeCalculator, calculate_polymarket_fees
from utils.logger import get_logger
from utils.config_loader import get_config


@dataclass
class ArbitrageOpportunity:
    """
    Represents a detected arbitrage opportunity.
    """
    pair: MatchedPair
    venue_a_side: str  # "BUY_YES" or "BUY_NO"
    venue_b_side: str  # "BUY_YES" or "BUY_NO"
    price_a: float  # Price on venue A
    price_b: float  # Price on venue B
    quantity: int  # Feasible quantity (contracts)
    gross_edge: float  # 1.0 - (price_yes + price_no)
    fees: float  # Total fees (dollars)
    slippage_estimate: float  # Estimated slippage (dollars)
    friction: float  # Total friction (slippage + gas)
    net_edge: float  # Net edge after all costs
    expected_pnl: float  # Expected profit (net_edge × quantity)
    timestamp: datetime = field(default_factory=datetime.utcnow)
    
    def to_dict(self) -> Dict:
        """Convert to dictionary for serialization."""
        return {
            "pair_id": f"{self.pair.market_a.id}_{self.pair.market_b.id}",
            "market_a_title": self.pair.market_a.title,
            "market_b_title": self.pair.market_b.title,
            "venue_a": self.pair.venue_a,
            "venue_b": self.pair.venue_b,
            "venue_a_side": self.venue_a_side,
            "venue_b_side": self.venue_b_side,
            "price_a": self.price_a,
            "price_b": self.price_b,
            "quantity": self.quantity,
            "gross_edge": self.gross_edge,
            "fees": self.fees,
            "slippage_estimate": self.slippage_estimate,
            "friction": self.friction,
            "net_edge": self.net_edge,
            "expected_pnl": self.expected_pnl,
            "is_allowlisted": self.pair.is_allowlisted,
            "timestamp": self.timestamp.isoformat()
        }


class ArbitrageEngine:
    """
    Detects and ranks arbitrage opportunities across matched pairs.
    """
    
    def __init__(
        self,
        fee_calculator: KalshiFeeCalculator,
        polymarket_ingest,
        kalshi_ingest
    ):
        self.logger = get_logger("arb_engine")
        
        self.fee_calculator = fee_calculator
        self.polymarket_ingest = polymarket_ingest
        self.kalshi_ingest = kalshi_ingest
        
        # Load config
        self.edge_floor = get_config("thresholds.edge_floor", 0.5)  # cents
        self.slippage_buffer = get_config("thresholds.slippage_buffer", 0.02)  # 2%
        self.cool_down_per_market = get_config("rate_limiting.cool_down_per_market", 60)  # seconds
        
        # Track last execution time per market
        self._last_execution: Dict[str, float] = {}
        
        self.logger.info(
            f"Arbitrage engine initialized (edge_floor: {self.edge_floor}¢, "
            f"slippage_buffer: {self.slippage_buffer * 100}%)"
        )
    
    def _get_order_books(
        self, pair: MatchedPair, outcome_a: str = "YES", outcome_b: str = "YES"
    ) -> Tuple[Optional[OrderBook], Optional[OrderBook]]:
        """
        Fetch order books for both venues in a matched pair.
        
        Args:
            pair: Matched pair
            outcome_a: Outcome to fetch for venue A (YES or NO)
            outcome_b: Outcome to fetch for venue B (YES or NO)
            
        Returns:
            Tuple of (order_book_a, order_book_b)
        """
        # Get order books from ingestion services
        book_a = None
        book_b = None
        
        if pair.venue_a == "polymarket":
            # For Polymarket, fetch the specified outcome directly
            book_a = self.polymarket_ingest.get_order_book(pair.market_a.id, outcome_a)
        elif pair.venue_a == "kalshi":
            # Kalshi only has YES books; NO is synthesized
            book_a = self.kalshi_ingest.get_order_book(pair.market_a.id, "YES")
        
        if pair.venue_b == "polymarket":
            # For Polymarket, fetch the specified outcome directly
            book_b = self.polymarket_ingest.get_order_book(pair.market_b.id, outcome_b)
        elif pair.venue_b == "kalshi":
            # Kalshi only has YES books; NO is synthesized
            book_b = self.kalshi_ingest.get_order_book(pair.market_b.id, "YES")
        
        return book_a, book_b
    
    def _simulate_fill(
        self, order_book: OrderBook, side: str, max_quantity: int
    ) -> Tuple[float, int]:
        """
        Simulate filling an order against the order book.
        
        Args:
            order_book: Order book to fill against
            side: "BUY" or "SELL"
            max_quantity: Maximum quantity to fill
            
        Returns:
            Tuple of (average_fill_price, filled_quantity)
        """
        if side == "BUY":
            # Buy from asks
            orders = order_book.asks
        else:
            # Sell to bids
            orders = order_book.bids
        
        if not orders:
            return 0.0, 0
        
        total_cost = 0.0
        filled = 0
        
        for order in orders:
            if filled >= max_quantity:
                break
            
            fill_qty = min(order.quantity, max_quantity - filled)
            total_cost += fill_qty * order.price
            filled += fill_qty
        
        if filled == 0:
            return 0.0, 0
        
        avg_price = total_cost / filled
        return avg_price, filled
    
    def _calculate_slippage(
        self,
        book_a: OrderBook,
        book_b: OrderBook,
        side_a: str,
        side_b: str,
        quantity: int
    ) -> float:
        """
        Estimate slippage for executing both legs.
        
        Args:
            book_a: Order book for venue A
            book_b: Order book for venue B
            side_a: Side for venue A
            side_b: Side for venue B
            quantity: Trade quantity
            
        Returns:
            Estimated slippage in dollars
        """
        # Get top-of-book prices
        if side_a == "BUY" and book_a.asks:
            best_price_a = book_a.asks[0].price
        elif side_a == "SELL" and book_a.bids:
            best_price_a = book_a.bids[0].price
        else:
            return 0.0
        
        if side_b == "BUY" and book_b.asks:
            best_price_b = book_b.asks[0].price
        elif side_b == "SELL" and book_b.bids:
            best_price_b = book_b.bids[0].price
        else:
            return 0.0
        
        # Simulate fills
        avg_price_a, _ = self._simulate_fill(book_a, side_a, quantity)
        avg_price_b, _ = self._simulate_fill(book_b, side_b, quantity)
        
        # Calculate slippage
        slippage_a = abs(avg_price_a - best_price_a) * quantity
        slippage_b = abs(avg_price_b - best_price_b) * quantity
        
        # Apply slippage buffer
        total_slippage = (slippage_a + slippage_b) * (1 + self.slippage_buffer)
        
        return total_slippage
    
    def calculate_edge(
        self, pair: MatchedPair, book_a: OrderBook = None, book_b: OrderBook = None
    ) -> Optional[ArbitrageOpportunity]:
        """
        Calculate arbitrage edge for a matched pair.
        
        Args:
            pair: Matched pair
            book_a: Order book for venue A (optional, will fetch if None)
            book_b: Order book for venue B (optional, will fetch if None)
            
        Returns:
            ArbitrageOpportunity if edge exists, else None
        """
        # Fetch YES books if not provided
        if not book_a or not book_b:
            book_a, book_b = self._get_order_books(pair, "YES", "YES")
        
        if not book_a or not book_b:
            return None
        
        if not book_a.asks or not book_a.bids or not book_b.asks or not book_b.bids:
            return None
        
        # Check both directions:
        # Direction 1: Buy YES on A, Buy NO on B
        # Direction 2: Buy NO on A, Buy YES on B
        
        opportunities = []
        
        # Direction 1: Buy YES on A, Buy NO on B
        price_yes_a = book_a.asks[0].price  # Buy YES on A
        
        # For venue B buying NO:
        # - Polymarket: fetch NO order book directly and use its asks
        # - Kalshi: synthesize by selling YES (1 - bid price)
        if pair.venue_b == "polymarket":
            # Fetch NO order book directly for Polymarket
            book_b_no = self.polymarket_ingest.get_order_book(pair.market_b.id, "NO")
            if book_b_no and book_b_no.asks:
                price_no_b_effective = book_b_no.asks[0].price
                qty_b = sum(o.quantity for o in book_b_no.asks[:5])
            else:
                price_no_b_effective = 0
                qty_b = 0
        else:
            # Kalshi: buying NO = selling YES, use bids
            price_no_b_effective = 1.0 - book_b.bids[0].price if book_b.bids else 0
            qty_b = sum(o.quantity for o in book_b.bids[:5])
        
        gross_edge_1 = 1.0 - (price_yes_a + price_no_b_effective)
        
        if gross_edge_1 > 0 and qty_b > 0:
            # Determine feasible quantity
            # For A: buying YES, use asks
            qty_a = sum(o.quantity for o in book_a.asks[:5])
            # qty_b already calculated above based on venue type
            quantity = min(qty_a, qty_b, get_config("execution.max_position_size", 100))
            
            if quantity > 0:
                # Calculate fees
                fee_a = self._calculate_fee(pair.venue_a, pair.market_a.id, price_yes_a, quantity)
                fee_b = self._calculate_fee(pair.venue_b, pair.market_b.id, price_no_b_effective, quantity)
                total_fees = fee_a + fee_b
                
                # Calculate slippage: BUY on A (use asks), SELL on B (use bids, for NO purchase)
                slippage = self._calculate_slippage(book_a, book_b, "BUY", "SELL", quantity)
                
                # Calculate friction
                friction = slippage / quantity if quantity > 0 else 0
                
                # Calculate net edge (per contract)
                net_edge = gross_edge_1 - (total_fees / quantity) - friction
                
                if net_edge > 0:
                    expected_pnl = net_edge * quantity
                    
                    opp = ArbitrageOpportunity(
                        pair=pair,
                        venue_a_side="BUY_YES",
                        venue_b_side="BUY_NO",
                        price_a=price_yes_a,
                        price_b=price_no_b_effective,
                        quantity=quantity,
                        gross_edge=gross_edge_1,
                        fees=total_fees,
                        slippage_estimate=slippage,
                        friction=friction,
                        net_edge=net_edge,
                        expected_pnl=expected_pnl
                    )
                    opportunities.append(opp)
        
        # Direction 2: Buy NO on A, Buy YES on B
        # For venue A buying NO:
        # - Polymarket: fetch NO order book directly and use its asks
        # - Kalshi: synthesize by selling YES (1 - bid price)
        if pair.venue_a == "polymarket":
            # Fetch NO order book directly for Polymarket
            book_a_no = self.polymarket_ingest.get_order_book(pair.market_a.id, "NO")
            if book_a_no and book_a_no.asks:
                price_no_a_effective = book_a_no.asks[0].price
                qty_a = sum(o.quantity for o in book_a_no.asks[:5])
            else:
                price_no_a_effective = 0
                qty_a = 0
        else:
            # Kalshi: buying NO = selling YES, use bids
            price_no_a_effective = 1.0 - book_a.bids[0].price if book_a.bids else 0
            qty_a = sum(o.quantity for o in book_a.bids[:5])
        
        # Buy YES on B = use B's asks
        price_yes_b = book_b.asks[0].price
        
        gross_edge_2 = 1.0 - (price_no_a_effective + price_yes_b)
        
        if gross_edge_2 > 0 and qty_a > 0:
            # qty_a already calculated above based on venue type
            # For B: buying YES, use asks
            qty_b = sum(o.quantity for o in book_b.asks[:5])
            quantity = min(qty_a, qty_b, get_config("execution.max_position_size", 100))
            
            if quantity > 0:
                fee_a = self._calculate_fee(pair.venue_a, pair.market_a.id, price_no_a_effective, quantity)
                fee_b = self._calculate_fee(pair.venue_b, pair.market_b.id, price_yes_b, quantity)
                total_fees = fee_a + fee_b
                
                # Calculate slippage: SELL on A (use bids, for NO purchase), BUY on B (use asks)
                slippage = self._calculate_slippage(book_a, book_b, "SELL", "BUY", quantity)
                friction = slippage / quantity if quantity > 0 else 0
                
                net_edge = gross_edge_2 - (total_fees / quantity) - friction
                
                if net_edge > 0:
                    expected_pnl = net_edge * quantity
                    
                    opp = ArbitrageOpportunity(
                        pair=pair,
                        venue_a_side="BUY_NO",
                        venue_b_side="BUY_YES",
                        price_a=price_no_a_effective,
                        price_b=price_yes_b,
                        quantity=quantity,
                        gross_edge=gross_edge_2,
                        fees=total_fees,
                        slippage_estimate=slippage,
                        friction=friction,
                        net_edge=net_edge,
                        expected_pnl=expected_pnl
                    )
                    opportunities.append(opp)
        
        # Return best opportunity
        if opportunities:
            best_opp = max(opportunities, key=lambda x: x.expected_pnl)
            
            self.logger.debug(
                f"Edge detected: {pair.market_a.title[:30]}... | "
                f"Gross: {best_opp.gross_edge * 100:.2f}¢ | "
                f"Net: {best_opp.net_edge * 100:.2f}¢ | "
                f"PnL: ${best_opp.expected_pnl:.2f}"
            )
            
            return best_opp
        
        return None
    
    def _calculate_fee(self, venue: str, market_id: str, price: float, quantity: int) -> float:
        """
        Calculate fee for a trade on a specific venue.
        
        Args:
            venue: Venue name
            market_id: Market ID
            price: Trade price
            quantity: Trade quantity
            
        Returns:
            Fee in dollars
        """
        if venue.lower() == "polymarket":
            return calculate_polymarket_fees(quantity)
        elif venue.lower() == "kalshi":
            return self.fee_calculator.calculate_taker_fee(market_id, price, quantity)
        else:
            return 0.0
    
    def find_opportunities(self, pairs: List[MatchedPair]) -> List[ArbitrageOpportunity]:
        """
        Find arbitrage opportunities across all matched pairs.
        
        Args:
            pairs: List of matched pairs
            
        Returns:
            List of arbitrage opportunities
        """
        self.logger.debug(f"Scanning {len(pairs)} pairs for opportunities")
        
        opportunities = []
        
        for pair in pairs:
            if not pair.is_active:
                continue
            
            # Fetch order books
            book_a, book_b = self._get_order_books(pair)
            
            if not book_a or not book_b:
                continue
            
            # Calculate edge
            opportunity = self.calculate_edge(pair, book_a, book_b)
            
            if opportunity:
                # Check if net edge meets threshold
                if opportunity.net_edge * 100 >= self.edge_floor:
                    opportunities.append(opportunity)
        
        self.logger.info(f"Found {len(opportunities)} opportunities above threshold")
        
        return opportunities
    
    def rank_opportunities(self, opportunities: List[ArbitrageOpportunity]) -> List[ArbitrageOpportunity]:
        """
        Rank opportunities by expected PnL and apply cool-down filters.
        
        Args:
            opportunities: List of opportunities
            
        Returns:
            Ranked and filtered list
        """
        if not opportunities:
            return []
        
        # Filter by cool-down
        now = time.time()
        filtered = []
        
        for opp in opportunities:
            pair_key = f"{opp.pair.market_a.id}_{opp.pair.market_b.id}"
            last_exec = self._last_execution.get(pair_key, 0)
            
            if now - last_exec >= self.cool_down_per_market:
                filtered.append(opp)
        
        # Sort by expected PnL (descending)
        ranked = sorted(filtered, key=lambda x: x.expected_pnl, reverse=True)
        
        self.logger.info(
            f"Ranked {len(ranked)} opportunities (filtered {len(opportunities) - len(ranked)} "
            f"due to cool-down)"
        )
        
        return ranked
    
    def mark_executed(self, opportunity: ArbitrageOpportunity):
        """
        Mark an opportunity as executed (for cool-down tracking).
        
        Args:
            opportunity: Executed opportunity
        """
        pair_key = f"{opportunity.pair.market_a.id}_{opportunity.pair.market_b.id}"
        self._last_execution[pair_key] = time.time()
        
        self.logger.debug(f"Marked {pair_key} as executed (cool-down active)")
    
    def get_current_opportunities(self) -> List[ArbitrageOpportunity]:
        """
        Get currently tracked opportunities (for API/UI).
        
        Returns:
            List of current opportunities
        """
        # This would be called by the web server
        # For now, return empty list (opportunities are found on-demand)
        return []

