"""
Kalshi Order Execution Service

Handles order placement, cancellation, and status tracking on Kalshi.
Implements RSA-PSS authentication and YES-only order conversion.
"""

import asyncio
import time
import uuid
from typing import Optional, Dict, Any
from base64 import b64encode
from hashlib import sha256

import aiohttp
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.backends import default_backend

from models.order import Order, OrderStatus, OrderType, OrderSide
from utils.logger import get_logger
from utils.config_loader import get_config


class KalshiExecutor:
    """
    Executes orders on Kalshi using authenticated REST API.
    """
    
    def __init__(self):
        self.logger = get_logger("executor.kalshi")
        
        # Load credentials
        self.api_key = get_config("env.KALSHI_API_KEY", "")
        self.api_secret = get_config("env.KALSHI_API_SECRET", "")
        demo_mode_value = get_config("env.KALSHI_DEMO_MODE", "true")
        # Handle both boolean and string config values
        if isinstance(demo_mode_value, bool):
            demo_mode = demo_mode_value
        else:
            demo_mode = str(demo_mode_value).lower() == "true"
        
        if not self.api_key or not self.api_secret:
            self.logger.warning("Kalshi credentials not configured")
        
        # Base URL
        if demo_mode:
            self.base_url = "https://demo-api.kalshi.co/trade-api/v2"
        else:
            self.base_url = "https://api.elections.kalshi.com/trade-api/v2"
        
        # Load private key
        self._load_private_key()
        
        # Session
        self.session: Optional[aiohttp.ClientSession] = None
        
        # Config
        self.max_retries = get_config("execution.max_retries", 3)
        self.timeout = get_config("execution.atomic_execution_timeout", 10)
        
        self.logger.info(f"Kalshi executor initialized (demo_mode: {demo_mode})")
    
    def _load_private_key(self):
        """Load RSA private key from API secret."""
        try:
            self.private_key = serialization.load_pem_private_key(
                self.api_secret.encode(),
                password=None,
                backend=default_backend()
            )
        except Exception as e:
            self.logger.error(f"Failed to load private key: {e}")
            self.private_key = None
    
    def _generate_signature(self, timestamp: int, method: str, path: str) -> str:
        """
        Generate RSA-PSS signature for Kalshi authentication per official spec.
        
        Per Kalshi API docs:
        - Message format: timestamp + method + path (no separators)
        - Signature algorithm: RSA-PSS with SHA-256
        - Encoding: Base64
        
        Args:
            timestamp: Unix timestamp in milliseconds
            method: HTTP method in uppercase (GET, POST, DELETE, etc.)
            path: API endpoint path starting with / (e.g., /trade-api/v2/portfolio/orders)
            
        Returns:
            Base64-encoded signature
        """
        if not self.private_key:
            return ""
        
        # Ensure method is uppercase for canonical format
        method = method.upper()
        
        # Create message to sign: timestamp + method + path (per Kalshi spec)
        message = f"{timestamp}{method}{path}"
        
        # Sign with RSA-PSS
        signature = self.private_key.sign(
            message.encode(),
            padding.PSS(
                mgf=padding.MGF1(hashes.SHA256()),
                salt_length=padding.PSS.MAX_LENGTH
            ),
            hashes.SHA256()
        )
        
        return b64encode(signature).decode()
    
    def _get_auth_headers(self, method: str, path: str) -> Dict[str, str]:
        """Generate authentication headers for Kalshi API."""
        timestamp = int(time.time() * 1000)
        signature = self._generate_signature(timestamp, method, path)
        
        return {
            "KALSHI-ACCESS-KEY": self.api_key,
            "KALSHI-ACCESS-TIMESTAMP": str(timestamp),
            "KALSHI-ACCESS-SIGNATURE": signature,
            "Content-Type": "application/json"
        }
    
    async def _ensure_session(self):
        """Ensure HTTP session is created."""
        if not self.session:
            self.session = aiohttp.ClientSession()
    
    def _convert_order_to_kalshi(self, order: Order) -> Dict[str, Any]:
        """
        Convert Order to Kalshi API format.
        
        Kalshi uses YES-only model:
        - Buy NO = Sell YES
        - Sell NO = Buy YES
        
        Args:
            order: Order to convert
            
        Returns:
            Dict with Kalshi order parameters
        """
        # Determine Kalshi side and price
        if order.outcome == "YES":
            kalshi_side = "buy" if order.side == OrderSide.BUY else "sell"
            yes_price = int(order.price * 100)  # Convert to cents
        else:  # NO
            # Invert side for NO orders
            kalshi_side = "sell" if order.side == OrderSide.BUY else "buy"
            # NO price = 100 - YES price
            yes_price = int((1.0 - order.price) * 100)
        
        # Determine order type
        if order.order_type == OrderType.IOC:
            order_type = "ioc"
        elif order.order_type == OrderType.MARKET:
            order_type = "market"
        else:
            order_type = "limit"
        
        payload = {
            "ticker": order.market_id,
            "side": kalshi_side,
            "type": order_type,
            "count": order.quantity,
            "client_order_id": str(uuid.uuid4())
        }
        
        # Add price for limit orders
        if order_type in ("limit", "ioc"):
            payload["yes_price"] = yes_price
        
        return payload
    
    async def place_order(self, order: Order) -> Order:
        """
        Place an order on Kalshi.
        
        Args:
            order: Order to place
            
        Returns:
            Updated order with ID and status
        """
        await self._ensure_session()
        
        self.logger.info(
            f"Placing order: {order.side.value} {order.quantity} {order.outcome} "
            f"@ ${order.price:.4f} on market {order.market_id}"
        )
        
        try:
            # Convert to Kalshi format
            payload = self._convert_order_to_kalshi(order)
            
            path = "/portfolio/orders"
            headers = self._get_auth_headers("POST", path)
            
            async with self.session.post(
                f"{self.base_url}{path}",
                json=payload,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=self.timeout)
            ) as response:
                if response.status == 200 or response.status == 201:
                    data = await response.json()
                    
                    # Update order
                    order.id = data.get("order", {}).get("order_id", "")
                    order.status = OrderStatus.SUBMITTED
                    order.submitted_at = time.time()
                    
                    self.logger.info(f"Order placed successfully: {order.id}")
                    return order
                else:
                    error_text = await response.text()
                    self.logger.error(f"Order placement failed: {response.status} - {error_text}")
                    
                    order.status = OrderStatus.FAILED
                    order.error_message = error_text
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
        Cancel an order on Kalshi.
        
        Args:
            order_id: Order ID to cancel
            
        Returns:
            True if cancelled successfully
        """
        await self._ensure_session()
        
        self.logger.info(f"Cancelling order: {order_id}")
        
        try:
            path = f"/portfolio/orders/{order_id}"
            headers = self._get_auth_headers("DELETE", path)
            
            async with self.session.delete(
                f"{self.base_url}{path}",
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=5)
            ) as response:
                if response.status == 200:
                    self.logger.info(f"Order cancelled: {order_id}")
                    return True
                else:
                    error_text = await response.text()
                    self.logger.warning(f"Cancel failed: {response.status} - {error_text}")
                    return False
        
        except Exception as e:
            self.logger.error(f"Cancel error: {e}")
            return False
    
    async def get_order_status(self, order_id: str) -> Optional[Order]:
        """
        Get order status from Kalshi.
        
        Args:
            order_id: Order ID
            
        Returns:
            Order object with updated status
        """
        await self._ensure_session()
        
        try:
            path = f"/portfolio/orders/{order_id}"
            headers = self._get_auth_headers("GET", path)
            
            async with self.session.get(
                f"{self.base_url}{path}",
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=5)
            ) as response:
                if response.status == 200:
                    data = await response.json()
                    order_data = data.get("order", {})
                    
                    # Parse status
                    status_str = order_data.get("status", "").lower()
                    if status_str == "filled":
                        status = OrderStatus.FILLED
                    elif status_str == "canceled":
                        status = OrderStatus.CANCELLED
                    elif status_str in ("open", "pending", "resting"):
                        status = OrderStatus.SUBMITTED
                    else:
                        status = OrderStatus.FAILED
                    
                    # Parse side and outcome (reverse Kalshi conversion)
                    kalshi_side = order_data.get("side", "buy")
                    # For simplicity, assume YES outcome (proper parsing would need market context)
                    outcome = "YES"
                    side = OrderSide.BUY if kalshi_side == "buy" else OrderSide.SELL
                    
                    # Create order
                    order = Order(
                        market_id=order_data.get("ticker", ""),
                        venue="kalshi",
                        outcome=outcome,
                        side=side,
                        order_type=OrderType.LIMIT,
                        price=order_data.get("yes_price", 0) / 100.0,
                        quantity=order_data.get("remaining_count", 0) + order_data.get("filled_count", 0),
                        status=status
                    )
                    order.id = order_id
                    
                    if status == OrderStatus.FILLED:
                        order.filled_quantity = order_data.get("filled_count", 0)
                        order.filled_at = time.time()
                    else:
                        order.filled_quantity = order_data.get("filled_count", 0)
                    
                    return order
                else:
                    self.logger.warning(f"Failed to get order status: {response.status}")
                    return None
        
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
        
        # Wait for fill or cancel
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

