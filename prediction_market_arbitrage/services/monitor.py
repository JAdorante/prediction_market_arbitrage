"""
Portfolio Monitor Service

Tracks PnL, monitors open positions, and triggers convergence-based exits.
"""

import asyncio
from datetime import datetime
from typing import Dict, List, Any, Optional

from models.trade import Trade
from utils.logger import get_logger
from utils.config_loader import get_config


class PortfolioMonitor:
    """
    Monitors portfolio positions, tracks PnL, and triggers convergence exits.
    """
    
    def __init__(
        self,
        database,
        polymarket_ingest,
        kalshi_ingest,
        execution_coordinator
    ):
        self.logger = get_logger("monitor")
        
        self.database = database
        self.polymarket_ingest = polymarket_ingest
        self.kalshi_ingest = kalshi_ingest
        self.execution_coordinator = execution_coordinator
        
        # Config
        self.convergence_check_interval = get_config("monitoring.convergence_check_interval", 10)
        self.take_profit_threshold = get_config("thresholds.take_profit_threshold", 1.0)
        self.convergence_epsilon = get_config("thresholds.convergence_epsilon", 0.01)
        self.alert_slippage_threshold = get_config("monitoring.alert_on_large_slippage_threshold", 0.05)
        self.alert_pnl_threshold = get_config("monitoring.alert_on_negative_pnl_threshold", -10.0)
        
        # Background task
        self._monitor_task: Optional[asyncio.Task] = None
        self._running = False
        
        self.logger.info("Portfolio monitor initialized")
    
    async def start(self):
        """Start background monitoring task."""
        self.logger.info("Starting portfolio monitor")
        self._running = True
        self._monitor_task = asyncio.create_task(self.monitor_convergence_loop())
    
    async def stop(self):
        """Stop background monitoring task."""
        self.logger.info("Stopping portfolio monitor")
        self._running = False
        
        if self._monitor_task:
            self._monitor_task.cancel()
            try:
                await self._monitor_task
            except asyncio.CancelledError:
                pass
    
    async def get_open_positions(self) -> Dict[str, List[Trade]]:
        """
        Get all open positions grouped by pair ID.
        
        Returns:
            Dict mapping pair_id to list of trades
        """
        # Query database for unsettled trades
        trades = await self.database.get_trades(is_settled=False)
        
        # Group by pair_id
        positions = {}
        for trade in trades:
            if trade.pair_id not in positions:
                positions[trade.pair_id] = []
            positions[trade.pair_id].append(trade)
        
        return positions
    
    async def calculate_unrealized_pnl(self, pair_id: str, trades: List[Trade]) -> float:
        """
        Calculate unrealized PnL for a position.
        
        Args:
            pair_id: Pair ID
            trades: List of trades in the position
            
        Returns:
            Unrealized PnL in dollars
        """
        if not trades:
            return 0.0
        
        total_pnl = 0.0
        
        for trade in trades:
            # Get current market price
            current_price = await self._get_current_price(
                trade.venue, trade.market_id, trade.outcome
            )
            
            if current_price is None:
                self.logger.warning(
                    f"Could not fetch current price for {trade.venue}:{trade.market_id}"
                )
                continue
            
            # Calculate mark-to-market PnL
            # If we bought, PnL = (current - entry) × quantity
            # If we sold, PnL = (entry - current) × quantity
            if trade.side.value == "BUY":
                position_pnl = (current_price - trade.price) * trade.quantity
            else:
                position_pnl = (trade.price - current_price) * trade.quantity
            
            # Subtract fees
            position_pnl -= trade.fees
            
            total_pnl += position_pnl
        
        return total_pnl
    
    async def _get_current_price(
        self, venue: str, market_id: str, outcome: str
    ) -> Optional[float]:
        """
        Get current mid-market price for a market outcome.
        
        Args:
            venue: Venue name
            market_id: Market ID
            outcome: Outcome (YES/NO)
            
        Returns:
            Mid price or None
        """
        try:
            if venue.lower() == "polymarket":
                order_book = self.polymarket_ingest.get_order_book(market_id, outcome)
            elif venue.lower() == "kalshi":
                order_book = self.kalshi_ingest.get_order_book(market_id, outcome)
            else:
                return None
            
            if not order_book:
                return None
            
            # Calculate mid price
            best_bid = order_book.bids[0].price if order_book.bids else None
            best_ask = order_book.asks[0].price if order_book.asks else None
            
            if best_bid is not None and best_ask is not None:
                return (best_bid + best_ask) / 2.0
            elif best_bid is not None:
                return best_bid
            elif best_ask is not None:
                return best_ask
            else:
                return None
        
        except Exception as e:
            self.logger.error(f"Error fetching current price: {e}")
            return None
    
    async def calculate_realized_pnl(self) -> float:
        """
        Calculate total realized PnL from settled trades.
        
        Returns:
            Total realized PnL in dollars
        """
        trades = await self.database.get_trades(is_settled=True)
        
        total_pnl = sum(trade.net_pnl for trade in trades if trade.net_pnl is not None)
        
        return total_pnl
    
    async def monitor_convergence_loop(self):
        """
        Background task that monitors positions for convergence.
        """
        self.logger.info("Starting convergence monitoring loop")
        
        while self._running:
            try:
                await asyncio.sleep(self.convergence_check_interval)
                
                # Get open positions
                positions = await self.get_open_positions()
                
                if not positions:
                    continue
                
                self.logger.debug(f"Monitoring {len(positions)} open positions")
                
                # Check each position
                for pair_id, trades in positions.items():
                    try:
                        # Calculate unrealized PnL
                        unrealized_pnl = await self.calculate_unrealized_pnl(pair_id, trades)
                        
                        self.logger.debug(
                            f"Position {pair_id}: {len(trades)} trades, "
                            f"Unrealized PnL: ${unrealized_pnl:.2f}"
                        )
                        
                        # Check for convergence
                        if unrealized_pnl >= self.take_profit_threshold:
                            # Check if spreads have converged
                            converged = await self._check_convergence_for_pair(pair_id, trades)
                            
                            if converged:
                                self.logger.info(
                                    f"Convergence detected for {pair_id}, unwinding position "
                                    f"(PnL: ${unrealized_pnl:.2f})"
                                )
                                
                                # Unwind position
                                success = await self.execution_coordinator.unwind_position(
                                    pair_id, trades
                                )
                                
                                if success:
                                    self.logger.info(f"Successfully unwound {pair_id}")
                                else:
                                    self.logger.warning(f"Failed to unwind {pair_id}")
                        
                        # Check for anomalies
                        await self._check_anomalies(trades, unrealized_pnl)
                    
                    except Exception as e:
                        self.logger.error(f"Error monitoring position {pair_id}: {e}")
            
            except asyncio.CancelledError:
                break
            except Exception as e:
                self.logger.error(f"Error in convergence monitoring loop: {e}")
        
        self.logger.info("Convergence monitoring loop stopped")
    
    async def _check_convergence_for_pair(
        self, pair_id: str, trades: List[Trade]
    ) -> bool:
        """
        Check if spreads have converged for a pair.
        
        Args:
            pair_id: Pair ID
            trades: Trades in the position
            
        Returns:
            True if converged
        """
        if not trades or len(trades) < 2:
            return False
        
        try:
            # Get venues and markets from trades
            venues = {trade.venue for trade in trades}
            if len(venues) < 2:
                return False
            
            # Get current prices for both venues
            prices = []
            for trade in trades[:2]:  # Check first two trades (should be on different venues)
                current_price = await self._get_current_price(
                    trade.venue, trade.market_id, trade.outcome
                )
                if current_price is not None:
                    prices.append(current_price)
            
            if len(prices) < 2:
                return False
            
            # Calculate spread
            spread = abs(prices[0] - prices[1])
            
            # Check if spread is below epsilon
            if spread < self.convergence_epsilon:
                self.logger.debug(
                    f"Convergence detected: spread {spread:.4f} < epsilon {self.convergence_epsilon}"
                )
                return True
            
            return False
        
        except Exception as e:
            self.logger.error(f"Error checking convergence: {e}")
            return False
    
    async def _check_anomalies(self, trades: List[Trade], unrealized_pnl: float):
        """
        Check for anomalous conditions and alert.
        
        Args:
            trades: Trades to check
            unrealized_pnl: Current unrealized PnL
        """
        # Check for large negative PnL
        if unrealized_pnl < self.alert_pnl_threshold:
            self.logger.warning(
                f"ALERT: Large negative PnL detected: ${unrealized_pnl:.2f} "
                f"(threshold: ${self.alert_pnl_threshold:.2f})"
            )
        
        # Check for large slippage (difference between expected and actual prices)
        for trade in trades:
            # This would require storing expected prices, simplified for now
            pass
    
    async def alert_on_anomaly(self, trade: Trade):
        """
        Alert on anomalous trade conditions.
        
        Args:
            trade: Trade to check
        """
        # Check for unusual conditions
        if trade.net_pnl is not None and trade.net_pnl < -5.0:
            self.logger.warning(
                f"ALERT: Negative PnL trade: {trade.venue}:{trade.market_id} "
                f"Net PnL: ${trade.net_pnl:.2f}"
            )
    
    async def get_portfolio_summary(self) -> Dict[str, Any]:
        """
        Get summary statistics for the portfolio.
        
        Returns:
            Dict with portfolio metrics
        """
        # Get all trades
        all_trades = await self.database.get_trades()
        settled_trades = [t for t in all_trades if t.settled_at is not None]
        open_trades = [t for t in all_trades if t.settled_at is None]
        
        # Calculate metrics
        total_realized_pnl = sum(
            t.net_pnl for t in settled_trades if t.net_pnl is not None
        )
        
        # Calculate unrealized PnL for open positions
        positions = await self.get_open_positions()
        total_unrealized_pnl = 0.0
        for pair_id, trades in positions.items():
            pnl = await self.calculate_unrealized_pnl(pair_id, trades)
            total_unrealized_pnl += pnl
        
        # Calculate win rate
        winning_trades = sum(1 for t in settled_trades if t.net_pnl and t.net_pnl > 0)
        win_rate = winning_trades / len(settled_trades) if settled_trades else 0.0
        
        # Calculate average edge
        avg_edge = 0.0
        if settled_trades:
            total_quantity = sum(t.quantity for t in settled_trades)
            if total_quantity > 0:
                avg_edge = total_realized_pnl / total_quantity
        
        summary = {
            "total_realized_pnl": total_realized_pnl,
            "total_unrealized_pnl": total_unrealized_pnl,
            "total_pnl": total_realized_pnl + total_unrealized_pnl,
            "open_positions_count": len(positions),
            "total_trades_count": len(all_trades),
            "settled_trades_count": len(settled_trades),
            "win_rate": win_rate,
            "average_edge": avg_edge,
            "timestamp": datetime.utcnow().isoformat()
        }
        
        return summary

