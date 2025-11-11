"""
Polymarket Order Execution Service

Handles order placement, cancellation, and status tracking on Polymarket CLOB.
"""

import asyncio
import time
import os
from typing import Optional, Dict, Any
from enum import Enum

import aiohttp
from py_clob_client.client import ClobClient
from py_clob_client.clob_types import OrderArgs, OrderType as ClobOrderType
from py_clob_client.constants import POLYGON

from models.order import Order, OrderStatus, OrderType, OrderSide
from utils.logger import get_logger
from utils.config_loader import get_config


class PolymarketExecutor:
    """
    Executes orders on Polymarket CLOB using py-clob-client.
    """
    
    def __init__(self):
        self.logger = get_logger("executor.polymarket")
        
        # Load credentials from environment
        self.private_key = os.getenv("POLYMARKET_PRIVATE_KEY", get_config("env.POLYMARKET_PRIVATE_KEY", ""))
        chain_id = int(os.getenv("POLYMARKET_CHAIN_ID", "137"))  # Default to Polygon mainnet
        host = os.getenv("POLYMARKET_HOST", "https://clob.polymarket.com")
        
        if not self.private_key:
            self.logger.warning("Polymarket private key not configured. Set POLYMARKET_PRIVATE_KEY in .env")
            self.client = None
        else:
            try:
                # Initialize py-clob-client
                # The client handles authentication, signing, and API requests
                self.client = ClobClient(
                    host=host,
                    key=self.private_key,
                    chain_id=chain_id
                )
                self.logger.info(f"Polymarket CLOB client initialized (chain_id={chain_id})")
            except Exception as e:
                self.logger.error(f"Failed to initialize Polymarket client: {e}")
                self.client = None
        
        # Session for fallback API calls if needed
        self.session: Optional[aiohttp.ClientSession] = None
        
        # Config
        self.max_retries = get_config("execution.max_retries", 3)
        self.timeout = get_config("execution.atomic_execution_timeout", 10)
        
        self.logger.info("Polymarket executor initialized")
    
    async def _ensure_session(self):
        """Ensure HTTP session is created."""
        if not self.session:
            self.session = aiohttp.ClientSession()
    
    def _convert_to_clob_order_type(self, order_type: OrderType) -> ClobOrderType:
        """Convert internal OrderType to py-clob-client OrderType."""
        if order_type == OrderType.LIMIT:
            return ClobOrderType.GTC  # Good-Till-Cancelled
        elif order_type == OrderType.IOC:
            return ClobOrderType.FOK  # Fill-Or-Kill (similar to IOC)
        elif order_type == OrderType.MARKET:
            return ClobOrderType.GTC  # Market orders don't have a direct equivalent
        else:
            return ClobOrderType.GTC
    
    async def place_order(self, order: Order) -> Order:
        """
        Place an order on Polymarket using py-clob-client.
        
        Args:
            order: Order to place
            
        Returns:
            Updated order with ID and status
        """
        if not self.client:
            self.logger.error("Polymarket client not initialized - check credentials")
            order.status = OrderStatus.FAILED
            order.error_message = "Client not initialized"
            return order
        
        self.logger.info(
            f"Placing order: {order.side.value} {order.quantity} {order.outcome} "
            f"@ ${order.price:.4f} on market {order.market_id}"
        )
        
        try:
            # Convert side to CLOB format
            side = "BUY" if order.side == OrderSide.BUY else "SELL"
            
            # Convert order type
            clob_order_type = self._convert_to_clob_order_type(order.order_type)
            
            # Create order args
            order_args = OrderArgs(
                price=order.price,
                size=order.quantity,
                side=side,
                token_id=order.outcome  # This should be the token_id, not "YES"/"NO"
            )
            
            # Place order using py-clob-client
            response = self.client.create_order(order_args, order_type=clob_order_type)
            
            if response and "orderID" in response:
                order.id = response["orderID"]
                order.status = OrderStatus.SUBMITTED
                order.submitted_at = time.time()
                
                self.logger.info(f"Order placed successfully: {order.id}")
                return order
            else:
                error_msg = response.get("error", "Unknown error") if isinstance(response, dict) else "Failed to place order"
                self.logger.error(f"Order placement failed: {error_msg}")
                
                order.status = OrderStatus.FAILED
                order.error_message = error_msg
                return order
        
        except asyncio.TimeoutError:
            self.logger.error("Order placement timeout")
            order.status = OrderStatus.FAILED
            order.error_message = "Timeout"
            return order
        
        except Exception as e:
            self.logger.error(f"Order placement error: {e}")
            order.status = OrderStatus.FAILED
            order.error_message = str(e)
            return order
    
    async def cancel_order(self, order_id: str) -> bool:
        """
        Cancel an order on Polymarket using py-clob-client.
        
        Args:
            order_id: Order ID to cancel
            
        Returns:
            True if cancelled successfully
        """
        if not self.client:
            self.logger.error("Polymarket client not initialized")
            return False
        
        self.logger.info(f"Cancelling order: {order_id}")
        
        try:
            response = self.client.cancel(order_id)
            
            if response and response.get("success"):
                self.logger.info(f"Order cancelled: {order_id}")
                return True
            else:
                error_msg = response.get("error", "Unknown error") if isinstance(response, dict) else "Failed"
                self.logger.warning(f"Cancel failed: {error_msg}")
                return False
        
        except Exception as e:
            self.logger.error(f"Cancel error: {e}")
            return False
    
    async def get_order_status(self, order_id: str) -> Optional[Order]:
        """
        Get order status from Polymarket using py-clob-client.
        
        Args:
            order_id: Order ID
            
        Returns:
            Order object with updated status
        """
        if not self.client:
            self.logger.error("Polymarket client not initialized")
            return None
        
        try:
            response = self.client.get_order(order_id)
            
            if not response:
                self.logger.warning(f"Failed to get order status for {order_id}")
                return None
            
            # Parse order status
            status_str = response.get("status", "").upper()
            if status_str == "MATCHED":
                status = OrderStatus.FILLED
            elif status_str == "CANCELLED":
                status = OrderStatus.CANCELLED
            elif status_str in ("LIVE", "PENDING"):
                status = OrderStatus.SUBMITTED
            else:
                status = OrderStatus.FAILED
            
            # Create order object
            order = Order(
                market_id=response.get("market", ""),
                venue="polymarket",
                outcome=response.get("asset_id", ""),
                side=OrderSide.BUY if response.get("side") == "BUY" else OrderSide.SELL,
                order_type=OrderType.LIMIT,
                price=float(response.get("price", 0)),
                quantity=int(float(response.get("original_size", response.get("size", 0)))),
                status=status
            )
            order.id = order_id
            
            if status == OrderStatus.FILLED:
                order.filled_quantity = int(float(response.get("size_matched", order.quantity)))
                order.filled_at = time.time()
            
            return order
        
        except Exception as e:
            self.logger.error(f"Get order status error: {e}")
            return None
    
    async def place_order_ioc(self, order: Order) -> Order:
        """
        Place an Immediate-Or-Cancel order and wait for result.
        
        Args:
            order: Order to place (will be converted to IOC)
            
        Returns:
            Updated order with final status
        """
        # Set order type to IOC
        order.order_type = OrderType.IOC
        
        # Place order
        order = await self.place_order(order)
        
        if order.status == OrderStatus.FAILED:
            return order
        
        # Wait for fill or cancel (IOC orders execute immediately)
        max_wait = 5.0  # seconds
        start_time = time.time()
        
        while time.time() - start_time < max_wait:
            await asyncio.sleep(0.5)
            
            # Check status
            updated_order = await self.get_order_status(order.id)
            
            if updated_order:
                if updated_order.status in (OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.FAILED):
                    self.logger.info(
                        f"IOC order resolved: {updated_order.status.value} "
                        f"({updated_order.filled_quantity}/{updated_order.quantity} filled)"
                    )
                    return updated_order
        
        # Timeout - cancel order
        self.logger.warning(f"IOC order timeout, cancelling: {order.id}")
        await self.cancel_order(order.id)
        order.status = OrderStatus.CANCELLED
        
        return order
    
    async def close(self):
        """Close HTTP session."""
        if self.session:
            await self.session.close()
            self.session = None

