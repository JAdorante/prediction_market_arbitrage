"""
Execution Coordinator

Handles atomic execution of arbitrage legs across venues.
Implements rollback logic for failed partial executions.
"""

import asyncio
from datetime import datetime
from typing import Optional, Tuple, List

from models.order import Order, OrderStatus, OrderSide, OrderType
from models.trade import Trade
from services.arb_engine import ArbitrageOpportunity
from utils.logger import get_logger
from utils.config_loader import get_config


class ExecutionCoordinator:
    """
    Coordinates atomic execution of cross-venue arbitrage legs.
    """
    
    def __init__(self, polymarket_executor, kalshi_executor, database):
        self.logger = get_logger("execution.coordinator")
        
        self.polymarket_executor = polymarket_executor
        self.kalshi_executor = kalshi_executor
        self.database = database
        
        # Config
        self.atomic_timeout = get_config("execution.atomic_execution_timeout", 10)
        self.take_profit_threshold = get_config("thresholds.take_profit_threshold", 1.0)
        self.convergence_epsilon = get_config("thresholds.convergence_epsilon", 0.01)
        
        self.logger.info("Execution coordinator initialized")
    
    def _create_order_from_opportunity(
        self,
        opportunity: ArbitrageOpportunity,
        is_venue_a: bool
    ) -> Order:
        """
        Create an Order object from an ArbitrageOpportunity.
        
        Args:
            opportunity: The arbitrage opportunity
            is_venue_a: True for venue A, False for venue B
            
        Returns:
            Order object
        """
        if is_venue_a:
            venue = opportunity.pair.venue_a
            market_id = opportunity.pair.market_a.id
            side_str = opportunity.venue_a_side
            price = opportunity.price_a
        else:
            venue = opportunity.pair.venue_b
            market_id = opportunity.pair.market_b.id
            side_str = opportunity.venue_b_side
            price = opportunity.price_b
        
        # Parse side string (e.g., "BUY_YES" -> BUY, YES)
        side_parts = side_str.split("_")
        side = OrderSide.BUY if side_parts[0] == "BUY" else OrderSide.SELL
        outcome = side_parts[1] if len(side_parts) > 1 else "YES"
        
        return Order(
            market_id=market_id,
            venue=venue,
            outcome=outcome,
            side=side,
            order_type=OrderType.IOC,
            price=price,
            quantity=opportunity.quantity
        )
    
    async def execute_arbitrage(
        self,
        opportunity: ArbitrageOpportunity,
        is_paper_trade: bool = True
    ) -> Tuple[Optional[Trade], Optional[Trade]]:
        """
        Execute both legs of an arbitrage opportunity atomically.
        
        Args:
            opportunity: The arbitrage opportunity to execute
            is_paper_trade: If True, simulate execution without real API calls
            
        Returns:
            Tuple of (trade_a, trade_b) or (None, None) if failed
        """
        self.logger.info(
            f"Executing arbitrage: {opportunity.pair.market_a.title[:40]}... | "
            f"Expected PnL: ${opportunity.expected_pnl:.2f} | "
            f"Paper trade: {is_paper_trade}"
        )
        
        # Create orders for both legs
        order_a = self._create_order_from_opportunity(opportunity, is_venue_a=True)
        order_b = self._create_order_from_opportunity(opportunity, is_venue_a=False)
        
        if is_paper_trade:
            # Simulate execution
            return await self._simulate_execution(opportunity, order_a, order_b)
        else:
            # Real execution
            return await self._execute_real(opportunity, order_a, order_b)
    
    async def _simulate_execution(
        self,
        opportunity: ArbitrageOpportunity,
        order_a: Order,
        order_b: Order
    ) -> Tuple[Trade, Trade]:
        """
        Simulate paper trade execution.
        
        Args:
            opportunity: The opportunity
            order_a: Order for venue A
            order_b: Order for venue B
            
        Returns:
            Tuple of simulated trades
        """
        self.logger.info("Simulating paper trade execution")
        
        # Simulate successful fills
        order_a.status = OrderStatus.FILLED
        order_a.filled_quantity = order_a.quantity
        order_a.filled_at = datetime.utcnow().timestamp()
        
        order_b.status = OrderStatus.FILLED
        order_b.filled_quantity = order_b.quantity
        order_b.filled_at = datetime.utcnow().timestamp()
        
        # Create trade records
        pair_id = f"{opportunity.pair.market_a.id}_{opportunity.pair.market_b.id}"
        
        trade_a = Trade(
            pair_id=pair_id,
            order_id="PAPER_" + str(hash(order_a)),
            market_id=order_a.market_id,
            venue=order_a.venue,
            outcome=order_a.outcome,
            side=order_a.side,
            price=order_a.price,
            quantity=order_a.quantity,
            fees=opportunity.fees / 2,  # Split fees
            is_paper_trade=True,
            executed_at=datetime.utcnow()
        )
        
        trade_b = Trade(
            pair_id=pair_id,
            order_id="PAPER_" + str(hash(order_b)),
            market_id=order_b.market_id,
            venue=order_b.venue,
            outcome=order_b.outcome,
            side=order_b.side,
            price=order_b.price,
            quantity=order_b.quantity,
            fees=opportunity.fees / 2,
            is_paper_trade=True,
            executed_at=datetime.utcnow()
        )
        
        # Calculate PnL
        gross_pnl = opportunity.gross_edge * opportunity.quantity
        trade_a.gross_pnl = gross_pnl / 2
        trade_a.net_pnl = gross_pnl / 2 - trade_a.fees
        trade_b.gross_pnl = gross_pnl / 2
        trade_b.net_pnl = gross_pnl / 2 - trade_b.fees
        
        # Save to database
        await self.database.save_trade(trade_a)
        await self.database.save_trade(trade_b)
        
        self.logger.info(
            f"Paper trade executed: {trade_a.quantity} contracts, "
            f"Net PnL: ${trade_a.net_pnl + trade_b.net_pnl:.2f}"
        )
        
        return trade_a, trade_b
    
    async def _execute_real(
        self,
        opportunity: ArbitrageOpportunity,
        order_a: Order,
        order_b: Order
    ) -> Tuple[Optional[Trade], Optional[Trade]]:
        """
        Execute real orders on both venues atomically.
        
        Args:
            opportunity: The opportunity
            order_a: Order for venue A
            order_b: Order for venue B
            
        Returns:
            Tuple of trades or (None, None) if failed
        """
        self.logger.info("Executing real orders on both venues")
        
        try:
            # Submit both orders concurrently
            executor_a = self._get_executor(order_a.venue)
            executor_b = self._get_executor(order_b.venue)
            
            results = await asyncio.wait_for(
                asyncio.gather(
                    executor_a.place_order_ioc(order_a),
                    executor_b.place_order_ioc(order_b),
                    return_exceptions=True
                ),
                timeout=self.atomic_timeout
            )
            
            order_a_result, order_b_result = results
            
            # Check if both succeeded
            if isinstance(order_a_result, Order) and order_a_result.status == OrderStatus.FILLED:
                if isinstance(order_b_result, Order) and order_b_result.status == OrderStatus.FILLED:
                    # Both filled successfully
                    self.logger.info("Both legs filled successfully")
                    
                    # Create trade records
                    pair_id = f"{opportunity.pair.market_a.id}_{opportunity.pair.market_b.id}"
                    
                    trade_a = self._create_trade_from_order(
                        order_a_result, pair_id, opportunity.fees / 2
                    )
                    trade_b = self._create_trade_from_order(
                        order_b_result, pair_id, opportunity.fees / 2
                    )
                    
                    # Calculate PnL
                    gross_pnl = opportunity.gross_edge * opportunity.quantity
                    trade_a.gross_pnl = gross_pnl / 2
                    trade_a.net_pnl = gross_pnl / 2 - trade_a.fees
                    trade_b.gross_pnl = gross_pnl / 2
                    trade_b.net_pnl = gross_pnl / 2 - trade_b.fees
                    
                    # Save to database
                    await self.database.save_trade(trade_a)
                    await self.database.save_trade(trade_b)
                    
                    return trade_a, trade_b
                else:
                    # Order B failed, cancel A
                    self.logger.warning("Order B failed, rolling back order A")
                    await executor_a.cancel_order(order_a_result.id)
                    return None, None
            else:
                # Order A failed
                if isinstance(order_b_result, Order) and order_b_result.status == OrderStatus.FILLED:
                    # Cancel B
                    self.logger.warning("Order A failed, rolling back order B")
                    await executor_b.cancel_order(order_b_result.id)
                
                self.logger.error("Execution failed on one or both legs")
                return None, None
        
        except asyncio.TimeoutError:
            self.logger.error("Execution timeout, attempting rollback")
            # Attempt to cancel both orders
            try:
                await asyncio.gather(
                    self._get_executor(order_a.venue).cancel_order(order_a.id) if order_a.id else asyncio.sleep(0),
                    self._get_executor(order_b.venue).cancel_order(order_b.id) if order_b.id else asyncio.sleep(0)
                )
            except Exception as e:
                self.logger.error(f"Rollback error: {e}")
            
            return None, None
        
        except Exception as e:
            self.logger.error(f"Execution error: {e}")
            return None, None
    
    def _get_executor(self, venue: str):
        """Get executor for a venue."""
        if venue.lower() == "polymarket":
            return self.polymarket_executor
        elif venue.lower() == "kalshi":
            return self.kalshi_executor
        else:
            raise ValueError(f"Unknown venue: {venue}")
    
    def _create_trade_from_order(self, order: Order, pair_id: str, fees: float) -> Trade:
        """Create a Trade object from a filled Order."""
        return Trade(
            pair_id=pair_id,
            order_id=order.id,
            market_id=order.market_id,
            venue=order.venue,
            outcome=order.outcome,
            side=order.side,
            price=order.price,
            quantity=order.filled_quantity,
            fees=fees,
            is_paper_trade=False,
            executed_at=datetime.utcnow()
        )
    
    async def check_convergence(self, pair, trades: List[Trade]) -> bool:
        """
        Check if a position has converged and should be unwound.
        
        Args:
            pair: MatchedPair object
            trades: List of trades in the position
            
        Returns:
            True if position should be unwound
        """
        # This is a placeholder - actual implementation would:
        # 1. Fetch current order books
        # 2. Calculate current spread
        # 3. Calculate unrealized PnL
        # 4. Return True if spread < epsilon and PnL > threshold
        
        # For now, return False (no convergence)
        return False
    
    async def unwind_position(self, pair_id: str, trades: List[Trade]) -> bool:
        """
        Unwind an open position by executing closing orders.
        
        Args:
            pair_id: Pair ID
            trades: List of trades to close
            
        Returns:
            True if unwound successfully
        """
        self.logger.info(f"Unwinding position for pair {pair_id}")
        
        if not trades:
            return True
        
        try:
            # Group trades by venue
            venue_trades = {}
            for trade in trades:
                if trade.venue not in venue_trades:
                    venue_trades[trade.venue] = []
                venue_trades[trade.venue].append(trade)
            
            # Create closing orders (opposite side)
            closing_orders = []
            for venue, venue_trade_list in venue_trades.items():
                for trade in venue_trade_list:
                    # Create opposite order
                    closing_side = OrderSide.SELL if trade.side == OrderSide.BUY else OrderSide.BUY
                    
                    closing_order = Order(
                        market_id=trade.market_id,
                        venue=venue,
                        outcome=trade.outcome,
                        side=closing_side,
                        order_type=OrderType.IOC,
                        price=trade.price,  # Use same price (will use market price in reality)
                        quantity=trade.quantity
                    )
                    closing_orders.append((closing_order, trade))
            
            # Execute closing orders
            results = []
            for closing_order, original_trade in closing_orders:
                executor = self._get_executor(closing_order.venue)
                result = await executor.place_order_ioc(closing_order)
                results.append((result, original_trade))
            
            # Check if all closed successfully
            all_filled = all(
                isinstance(r[0], Order) and r[0].status == OrderStatus.FILLED
                for r in results
            )
            
            if all_filled:
                # Update trades as settled
                for result_order, original_trade in results:
                    settlement_value = result_order.price * result_order.filled_quantity
                    await self.database.update_trade_settlement(
                        original_trade.id,
                        settlement_value,
                        datetime.utcnow()
                    )
                
                self.logger.info(f"Position unwound successfully: {pair_id}")
                return True
            else:
                self.logger.warning(f"Failed to unwind all trades for {pair_id}")
                return False
        
        except Exception as e:
            self.logger.error(f"Unwind error: {e}")
            return False

