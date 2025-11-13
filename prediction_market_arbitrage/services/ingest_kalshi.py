"""
Kalshi Market Data Ingestion Service

This module provides REST and WebSocket clients for fetching market data from Kalshi,
including active markets, order books, and real-time updates. Implements RSA-PSS
authentication for API access.
"""

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Any
from base64 import b64encode
from hashlib import sha256
from urllib.parse import urlparse

import aiohttp
import websockets
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.backends import default_backend

from models.market import Market, MarketMetadata
from models.order_book import OrderBook, PriceLevel as BookOrder
from utils.logger import get_logger
from utils.config_loader import get_config


class KalshiRESTClient:
    """
    Handles authenticated REST API requests to Kalshi.
    Implements RSA-PSS signature generation for authentication.
    """
    
    def __init__(self, api_key: str, api_secret: str, demo_mode: bool = True):
        self.api_key = api_key
        self.api_secret = api_secret
        self.demo_mode = demo_mode
        
        # Select base URL based on demo mode - normalize to have no trailing slash
        if demo_mode:
            self.base_url = "https://demo-api.kalshi.co/trade-api/v2"
        else:
            self.base_url = "https://api.elections.kalshi.com/trade-api/v2"
        
        # Ensure no trailing slash
        self.base_url = self.base_url.rstrip('/')
        
        self.logger = get_logger("kalshi.rest")
        self.session: Optional[aiohttp.ClientSession] = None
        
        # Load or generate RSA private key
        self._load_private_key()
        
        # Rate limiting
        self.max_requests_per_second = get_config("rate_limiting.max_requests_per_second", 10)
        self._request_timestamps: List[float] = []
    
    def _load_private_key(self):
        """Load RSA private key from API secret string."""
        try:
            # Try to load as PEM-encoded key
            self.private_key = serialization.load_pem_private_key(
                self.api_secret.encode(),
                password=None,
                backend=default_backend()
            )
            self.logger.info("Loaded RSA private key for Kalshi authentication")
        except Exception as e:
            self.logger.error(f"Failed to load private key: {e}")
            raise ValueError("Invalid Kalshi API secret key format")
    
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
            path: API endpoint path starting with / (e.g., /trade-api/v2/markets)
            
        Returns:
            Base64-encoded signature string
        """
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
        
        # Return base64-encoded signature
        return b64encode(signature).decode()
    
    def _get_auth_headers(self, method: str, path: str) -> Dict[str, str]:
        """Generate authentication headers for Kalshi API request."""
        timestamp = int(time.time() * 1000)
        signature = self._generate_signature(timestamp, method, path)
        
        return {
            "KALSHI-ACCESS-KEY": self.api_key,
            "KALSHI-ACCESS-TIMESTAMP": str(timestamp),
            "KALSHI-ACCESS-SIGNATURE": signature,
            "Content-Type": "application/json"
        }
    
    async def _rate_limit(self):
        """Implement rate limiting to avoid hitting API limits."""
        now = time.time()
        # Remove timestamps older than 1 second
        self._request_timestamps = [ts for ts in self._request_timestamps if now - ts < 1.0]
        
        if len(self._request_timestamps) >= self.max_requests_per_second:
            sleep_time = 1.0 - (now - self._request_timestamps[0])
            if sleep_time > 0:
                await asyncio.sleep(sleep_time)
        
        self._request_timestamps.append(time.time())
    
    async def _request(
        self,
        method: str,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        json_data: Optional[Dict[str, Any]] = None,
        retry_count: int = 3
    ) -> Dict[str, Any]:
        """
        Make authenticated request to Kalshi API with retry logic.
        
        Args:
            method: HTTP method
            path: API endpoint path (must start with /)
            params: Query parameters
            json_data: JSON body data
            retry_count: Number of retries on failure
            
        Returns:
            Response JSON data
        """
        if not self.session:
            self.session = aiohttp.ClientSession()
        
        await self._rate_limit()
        
        # Validate and normalize path to start with /
        if not path.startswith('/'):
            path = '/' + path
        
        # For signature, we need the full path including /trade-api/v2
        # Extract the path component from base_url
        parsed_base = urlparse(self.base_url)
        full_path = parsed_base.path + path
        
        # Construct URL by direct concatenation (base_url has no trailing slash)
        url = self.base_url + path
        headers = self._get_auth_headers(method, full_path)
        
        # Debug log the signature path when DEBUG level is active
        self.logger.debug(f"Request: {method} {url} (signature path: {full_path})")
        
        for attempt in range(retry_count):
            try:
                async with self.session.request(
                    method,
                    url,
                    headers=headers,
                    params=params,
                    json=json_data,
                    timeout=aiohttp.ClientTimeout(total=10)
                ) as response:
                    if response.status == 200:
                        data = await response.json()
                        return data
                    elif response.status == 429:
                        # Rate limited
                        retry_after = int(response.headers.get("Retry-After", 5))
                        self.logger.warning(f"Rate limited, waiting {retry_after}s")
                        await asyncio.sleep(retry_after)
                        continue
                    elif response.status in (401, 403):
                        # Auth error - log details for debugging
                        error_text = await response.text()
                        self.logger.error(
                            f"Authentication failed: {response.status} | "
                            f"Method: {method} | URL: {url} | Path: {full_path} | "
                            f"Response: {error_text}"
                        )
                        raise ValueError("Kalshi authentication failed")
                    else:
                        error_text = await response.text()
                        self.logger.warning(
                            f"Request failed | Method: {method} | URL: {url} | "
                            f"Status: {response.status} | Response: {error_text}"
                        )
                        if attempt < retry_count - 1:
                            await asyncio.sleep(2 ** attempt)
                            continue
                        raise aiohttp.ClientError(f"Request failed: {error_text}")
            
            except asyncio.TimeoutError:
                self.logger.warning(f"Request timeout (attempt {attempt + 1}/{retry_count})")
                if attempt < retry_count - 1:
                    await asyncio.sleep(2 ** attempt)
                    continue
                raise
            except Exception as e:
                self.logger.error(f"Request error: {e}")
                if attempt < retry_count - 1:
                    await asyncio.sleep(2 ** attempt)
                    continue
                raise
        
        raise Exception("Max retries exceeded")
    
    async def fetch_active_markets(self) -> List[Market]:
        """
        Fetch all active markets from Kalshi.
        
        Returns:
            List of Market objects
        """
        self.logger.debug(
            f"Fetching active markets from Kalshi "
            f"({'DEMO' if self.demo_mode else 'LIVE'} mode)"
        )
        
        try:
            # Try with "open" status first (demo API compatibility)
            try:
                data = await self._request("GET", "/markets", params={"status": "open"})
            except Exception:
                # Fallback: try without status filter
                self.logger.debug("Retrying markets fetch without status filter")
                data = await self._request("GET", "/markets")
            
            markets = []
            market_list = data.get("markets", [])
            
            for market_data in market_list:
                # Parse Kalshi market to our Market model
                market = self._parse_market(market_data)
                if market:
                    markets.append(market)
            
            self.logger.info(
                f"Fetched {len(markets)} active markets from Kalshi "
                f"({'DEMO' if self.demo_mode else 'LIVE'} mode)"
            )
            
            # If zero markets, emit WARNING with actionable hints
            if len(markets) == 0:
                self.logger.warning(
                    f"No markets returned from Kalshi API. Possible causes:\n"
                    f"  - Demo mode enabled but demo API has no active markets\n"
                    f"  - Invalid or expired API credentials\n"
                    f"  - API endpoint unavailable\n"
                    f"  - Try switching demo_mode (current: {self.demo_mode})\n"
                    f"  - Check credentials and network connectivity"
                )
            
            return markets
        
        except Exception as e:
            self.logger.error(
                f"Failed to fetch active markets from Kalshi "
                f"({'DEMO' if self.demo_mode else 'LIVE'} mode): {e}"
            )
            return []
    
    def _parse_market(self, data: Dict[str, Any]) -> Optional[Market]:
        """Parse Kalshi market data to Market model."""
        try:
            ticker = data.get("ticker")
            title = data.get("title", "")
            
            # Kalshi markets are binary YES/NO
            outcomes = ["YES", "NO"]
            
            # Parse resolution time
            close_time_str = data.get("close_time")
            resolution_time = None
            if close_time_str:
                try:
                    resolution_time = datetime.fromisoformat(close_time_str.replace("Z", "+00:00"))
                except Exception:
                    pass
            
            # Parse resolution source from market metadata
            resolution_source = data.get("ranged_group_name") or data.get("category", "kalshi")
            
            # Parse created_at time - use open_time or current time
            open_time_str = data.get("open_time")
            created_at = datetime.now(timezone.utc)
            if open_time_str:
                try:
                    created_at = datetime.fromisoformat(open_time_str.replace("Z", "+00:00"))
                except Exception:
                    pass
            
            # Build metadata dict (Market expects dict, not MarketMetadata object)
            metadata_dict = {
                "volume": data.get("volume", 0),
                "liquidity": data.get("liquidity", 0),
                "outcome_prices": {
                    "YES": data.get("yes_bid", 0) / 100.0 if data.get("yes_bid") else 0,
                    "NO": data.get("no_bid", 0) / 100.0 if data.get("no_bid") else 0
                },
                "ticker": ticker,
                "status": data.get("status"),
                "category": data.get("category"),
                "strike": data.get("strike"),
                "floor_strike": data.get("floor_strike"),
                "cap_strike": data.get("cap_strike")
            }
            
            return Market(
                id=ticker,
                venue="kalshi",
                title=title,
                description=data.get("subtitle", ""),
                outcomes=outcomes,
                is_binary=True,
                resolution_source=resolution_source,
                resolution_time=resolution_time,
                created_at=created_at,
                metadata=metadata_dict
            )
        
        except Exception as e:
            self.logger.warning(f"Failed to parse market {data.get('ticker')}: {e}")
            return None
    
    async def fetch_order_book(self, ticker: str) -> Optional[OrderBook]:
        """
        Fetch order book for a specific market.
        
        Args:
            ticker: Kalshi market ticker
            
        Returns:
            OrderBook object or None
        """
        try:
            data = await self._request("GET", f"/markets/{ticker}/orderbook")
            return self._parse_order_book(ticker, data)
        
        except Exception as e:
            self.logger.error(f"Failed to fetch order book for {ticker}: {e}")
            return None
    
    async def fetch_multiple_order_books(self, tickers: List[str]) -> Dict[str, OrderBook]:
        """
        Fetch order books for multiple markets concurrently.
        
        Args:
            tickers: List of market tickers
            
        Returns:
            Dict mapping ticker to OrderBook
        """
        tasks = [self.fetch_order_book(ticker) for ticker in tickers]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        
        order_books = {}
        for ticker, result in zip(tickers, results):
            if isinstance(result, OrderBook):
                order_books[ticker] = result
        
        return order_books
    
    def _parse_order_book(self, ticker: str, data: Dict[str, Any]) -> Optional[OrderBook]:
        """
        Parse Kalshi order book data to OrderBook model.
        
        Kalshi only has YES side orders. We convert to YES/NO representation:
        - YES buy orders = YES bids
        - YES sell orders = NO asks (buying NO)
        """
        try:
            orderbook_data = data.get("orderbook", {})
            
            yes_bids = []
            yes_asks = []
            no_bids = []
            no_asks = []
            
            # Parse YES side
            now = datetime.utcnow()
            for bid in orderbook_data.get("yes", []):
                if bid[0] == 1:  # Buy order
                    yes_bids.append(BookOrder(
                        price=bid[1] / 100.0,  # Kalshi uses cents
                        quantity=bid[2],
                        timestamp=now
                    ))
                else:  # Sell order (equivalent to buying NO)
                    no_asks.append(BookOrder(
                        price=(100 - bid[1]) / 100.0,
                        quantity=bid[2],
                        timestamp=now
                    ))
            
            # Parse NO side (if Kalshi provides it, otherwise infer from YES)
            for ask in orderbook_data.get("no", []):
                if ask[0] == 1:  # Buy NO
                    no_bids.append(BookOrder(
                        price=ask[1] / 100.0,
                        quantity=ask[2],
                        timestamp=now
                    ))
                else:  # Sell NO (equivalent to buying YES)
                    yes_asks.append(BookOrder(
                        price=(100 - ask[1]) / 100.0,
                        quantity=ask[2],
                        timestamp=now
                    ))
            
            # Sort orders
            yes_bids.sort(key=lambda x: x.price, reverse=True)
            yes_asks.sort(key=lambda x: x.price)
            no_bids.sort(key=lambda x: x.price, reverse=True)
            no_asks.sort(key=lambda x: x.price)
            
            # Create order books for both outcomes
            # For YES outcome
            return OrderBook(
                market_id=ticker,
                venue="kalshi",
                outcome="YES",
                bids=yes_bids,
                asks=yes_asks,
                last_updated=datetime.utcnow()
            )
        
        except Exception as e:
            self.logger.warning(f"Failed to parse order book for {ticker}: {e}")
            return None
    
    async def close(self):
        """Close the HTTP session."""
        if self.session:
            await self.session.close()
            self.session = None


class KalshiWebSocketClient:
    """
    Handles WebSocket connections to Kalshi for real-time order book updates.
    """
    
    def __init__(self, api_key: str, api_secret: str, demo_mode: bool = True):
        self.api_key = api_key
        self.api_secret = api_secret
        self.demo_mode = demo_mode
        
        if demo_mode:
            self.ws_url = "wss://demo-api.kalshi.co/trade-api/ws/v2"
        else:
            self.ws_url = "wss://api.elections.kalshi.com/trade-api/ws/v2"
        
        self.logger = get_logger("kalshi.websocket")
        self.websocket: Optional[websockets.WebSocketClientProtocol] = None
        self.subscribed_tickers: set = set()
        self._running = False
    
    async def connect(self) -> bool:
        """
        Establish WebSocket connection with Kalshi.
        
        Implements Kalshi WebSocket authentication protocol:
        1. Connect with auth headers (if supported) or send auth message
        2. Wait for authentication confirmation
        3. Enable ping/pong keepalive
        
        Returns:
            True if connected and authenticated successfully
        """
        try:
            # Generate auth headers for WebSocket connection
            timestamp = int(time.time() * 1000)
            # For WebSocket, path is typically /ws/v2
            ws_path = "/trade-api/ws/v2"
            
            # Load private key for signing if available
            try:
                from cryptography.hazmat.primitives import hashes, serialization
                from cryptography.hazmat.primitives.asymmetric import padding
                from cryptography.hazmat.backends import default_backend
                
                private_key = serialization.load_pem_private_key(
                    self.api_secret.encode(),
                    password=None,
                    backend=default_backend()
                )
                
                # Sign the connection request
                message = f"{timestamp}GET{ws_path}"
                signature = private_key.sign(
                    message.encode(),
                    padding.PSS(
                        mgf=padding.MGF1(hashes.SHA256()),
                        salt_length=padding.PSS.MAX_LENGTH
                    ),
                    hashes.SHA256()
                )
                
                from base64 import b64encode
                signature_b64 = b64encode(signature).decode()
                
                # Connect with auth headers using additional_headers (compatible with websockets library)
                auth_headers = {
                    "KALSHI-ACCESS-KEY": self.api_key,
                    "KALSHI-ACCESS-TIMESTAMP": str(timestamp),
                    "KALSHI-ACCESS-SIGNATURE": signature_b64
                }

                # Try with additional_headers parameter (websockets library compatible)
                try:
                    self.websocket = await websockets.connect(
                        self.ws_url,
                        additional_headers=auth_headers,
                        ping_interval=20,
                        ping_timeout=10
                    )

                    self.logger.info("WebSocket connected with auth headers")
                    self._running = True
                    return True

                except TypeError:
                    # If additional_headers not supported, try extra_headers
                    self.websocket = await websockets.connect(
                        self.ws_url,
                        extra_headers=auth_headers,
                        ping_interval=20,
                        ping_timeout=10
                    )

                    self.logger.info("WebSocket connected with auth headers")
                    self._running = True
                    return True

            except Exception as auth_error:
                self.logger.warning(f"WebSocket auth header creation failed: {auth_error}, falling back to message auth")

                # Fallback: connect without headers, send auth message with signature
                try:
                    self.websocket = await websockets.connect(
                        self.ws_url,
                        ping_interval=20,
                        ping_timeout=10
                    )

                    # Generate fresh timestamp and signature for message auth
                    msg_timestamp = int(time.time() * 1000)
                    msg_signature = private_key.sign(
                        f"{msg_timestamp}{self.api_key}".encode(),
                        padding.PSS(
                            mgf=padding.MGF1(hashes.SHA256()),
                            salt_length=padding.PSS.MAX_LENGTH
                        ),
                        hashes.SHA256()
                    )
                    msg_signature_b64 = b64encode(msg_signature).decode()

                    # Send authentication message with signature
                    auth_message = {
                        "cmd": "authenticate",
                        "params": {
                            "api_key": self.api_key,
                            "timestamp": msg_timestamp,
                            "signature": msg_signature_b64
                        }
                    }
                    await self.websocket.send(json.dumps(auth_message))

                    # Wait for auth response
                    response = await asyncio.wait_for(self.websocket.recv(), timeout=5.0)
                    response_data = json.loads(response)

                    if response_data.get("type") == "authenticated" or response_data.get("msg") == "authenticated":
                        self.logger.info("WebSocket authenticated successfully via message auth")
                        self._running = True
                        return True
                    else:
                        self.logger.error(f"WebSocket auth failed: {response_data}")
                        return False

                except Exception as fallback_error:
                    self.logger.error(f"Fallback message auth failed: {fallback_error}")
                    return False
        
        except Exception as e:
            self.logger.error(f"WebSocket connection failed: {e}")
            return False
    
    async def subscribe(self, tickers: List[str]):
        """
        Subscribe to order book updates for specified tickers.
        
        Uses Kalshi's official WebSocket subscription schema:
        {
            "cmd": "subscribe",
            "params": {
                "channels": ["orderbook_delta", "trade"],
                "market_ticker": "<TICKER>"
            }
        }
        """
        if not self.websocket:
            return
        
        for ticker in tickers:
            if ticker not in self.subscribed_tickers:
                subscribe_msg = {
                    "cmd": "subscribe",
                    "params": {
                        "channels": ["orderbook_delta", "trade"],
                        "market_ticker": ticker
                    }
                }
                await self.websocket.send(json.dumps(subscribe_msg))
                self.subscribed_tickers.add(ticker)
                self.logger.debug(f"Subscribed to {ticker}")
    
    async def unsubscribe(self, tickers: List[str]):
        """Unsubscribe from order book updates."""
        if not self.websocket:
            return
        
        for ticker in tickers:
            if ticker in self.subscribed_tickers:
                unsubscribe_msg = {
                    "cmd": "unsubscribe",
                    "params": {
                        "channels": ["orderbook_delta", "trade"],
                        "market_ticker": ticker
                    }
                }
                await self.websocket.send(json.dumps(unsubscribe_msg))
                self.subscribed_tickers.discard(ticker)
    
    async def stream_updates(self):
        """
        Stream order book updates from WebSocket.
        
        Yields:
            OrderBook objects with updated data
        """
        if not self.websocket:
            self.logger.error("WebSocket not connected")
            return
        
        try:
            while self._running:
                message = await asyncio.wait_for(self.websocket.recv(), timeout=30.0)
                data = json.loads(message)
                
                msg_type = data.get("type")
                
                if msg_type == "orderbook_delta":
                    # Parse order book update
                    order_book = self._parse_orderbook_delta(data)
                    if order_book:
                        yield order_book
                
                elif msg_type == "trade":
                    # Log trade but don't yield (we focus on order books)
                    self.logger.debug(f"Trade: {data.get('market_ticker')} @ {data.get('yes_price')}")
                
                elif msg_type == "ping":
                    # Respond to heartbeat with pong
                    await self.websocket.send(json.dumps({"cmd": "pong"}))
                
                elif msg_type == "error":
                    # Log error messages
                    self.logger.error(f"WebSocket error: {data.get('msg', data)}")
        
        except asyncio.TimeoutError:
            self.logger.warning("WebSocket timeout, reconnecting...")
            self._running = False
        except websockets.exceptions.ConnectionClosed:
            self.logger.warning("WebSocket connection closed")
            self._running = False
        except Exception as e:
            self.logger.error(f"WebSocket stream error: {e}")
            self._running = False
    
    def _parse_orderbook_delta(self, data: Dict[str, Any]) -> Optional[OrderBook]:
        """Parse orderbook delta message to OrderBook."""
        try:
            ticker = data.get("market_ticker")
            
            # Extract bids and asks from delta
            yes_bids = []
            yes_asks = []
            now = datetime.utcnow()
            
            for order in data.get("delta", {}).get("yes", []):
                side = order.get("side")
                price = order.get("price") / 100.0
                quantity = order.get("quantity", 0)
                
                if quantity > 0:
                    if side == "bid":
                        yes_bids.append(BookOrder(price=price, quantity=quantity, timestamp=now))
                    else:
                        yes_asks.append(BookOrder(price=price, quantity=quantity, timestamp=now))
            
            return OrderBook(
                market_id=ticker,
                venue="kalshi",
                outcome="YES",
                bids=sorted(yes_bids, key=lambda x: x.price, reverse=True),
                asks=sorted(yes_asks, key=lambda x: x.price),
                last_updated=datetime.utcnow()
            )
        
        except Exception as e:
            self.logger.warning(f"Failed to parse orderbook delta: {e}")
            return None
    
    async def close(self):
        """Close WebSocket connection."""
        self._running = False
        if self.websocket:
            await self.websocket.close()
            self.websocket = None


class KalshiIngestService:
    """
    Coordinator service for Kalshi market data ingestion.
    Manages REST and WebSocket clients, caches market data.
    """
    
    def __init__(self):
        self.logger = get_logger("kalshi.ingest")
        
        # Load config
        api_key = get_config("env.KALSHI_API_KEY", "")
        api_secret = get_config("env.KALSHI_API_SECRET", "")
        demo_mode_value = get_config("env.KALSHI_DEMO_MODE", "true")
        # Handle both boolean and string config values
        if isinstance(demo_mode_value, bool):
            demo_mode = demo_mode_value
        else:
            demo_mode = str(demo_mode_value).lower() == "true"
        
        if not api_key or not api_secret:
            self.logger.warning("Kalshi API credentials not configured")
        
        self.rest_client = KalshiRESTClient(api_key, api_secret, demo_mode)
        self.ws_client = KalshiWebSocketClient(api_key, api_secret, demo_mode)
        
        # Cache
        self.markets: Dict[str, Market] = {}
        self.order_books: Dict[str, Dict[str, OrderBook]] = {}  # ticker -> {outcome -> OrderBook}
        
        # Background tasks
        self._refresh_task: Optional[asyncio.Task] = None
        self._ws_task: Optional[asyncio.Task] = None
        self._running = False
        
        # Config
        self.refresh_interval = get_config("rate_limiting.market_poll_interval", 60)
    
    async def start(self):
        """Start ingestion service."""
        self.logger.info("Starting Kalshi ingestion service")
        self._running = True
        
        # Initial market fetch
        await self._refresh_markets()
        
        # Start background tasks
        self._refresh_task = asyncio.create_task(self._refresh_markets_loop())
        self._ws_task = asyncio.create_task(self._process_websocket_stream())
    
    async def stop(self):
        """Stop ingestion service."""
        self.logger.info("Stopping Kalshi ingestion service")
        self._running = False
        
        if self._refresh_task:
            self._refresh_task.cancel()
        if self._ws_task:
            self._ws_task.cancel()
        
        await self.rest_client.close()
        await self.ws_client.close()
    
    async def _refresh_markets(self):
        """Fetch markets via REST."""
        markets = await self.rest_client.fetch_active_markets()
        
        for market in markets:
            self.markets[market.id] = market
        
        self.logger.info(f"Cached {len(self.markets)} Kalshi markets")
    
    async def _refresh_markets_loop(self):
        """Background task to periodically refresh markets."""
        while self._running:
            try:
                await asyncio.sleep(self.refresh_interval)
                await self._refresh_markets()
            except asyncio.CancelledError:
                break
            except Exception as e:
                self.logger.error(f"Market refresh error: {e}")
    
    async def _process_websocket_stream(self):
        """Background task to process WebSocket order book updates."""
        while self._running:
            try:
                # Connect WebSocket
                connected = await self.ws_client.connect()
                if not connected:
                    await asyncio.sleep(5)
                    continue
                
                # Subscribe to all active markets
                tickers = list(self.markets.keys())
                if tickers:
                    # Subscribe in batches to avoid overwhelming
                    batch_size = 50
                    for i in range(0, len(tickers), batch_size):
                        batch = tickers[i:i + batch_size]
                        await self.ws_client.subscribe(batch)
                        await asyncio.sleep(0.1)
                
                # Process updates
                async for order_book in self.ws_client.stream_updates():
                    if order_book.market_id not in self.order_books:
                        self.order_books[order_book.market_id] = {}
                    self.order_books[order_book.market_id][order_book.outcome] = order_book
            
            except asyncio.CancelledError:
                break
            except Exception as e:
                self.logger.error(f"WebSocket stream error: {e}")
                await asyncio.sleep(5)
    
    def get_markets(self) -> List[Market]:
        """Get all cached markets."""
        return list(self.markets.values())
    
    def get_order_book(self, ticker: str, outcome: str = "YES") -> Optional[OrderBook]:
        """
        Get order book for a specific market and outcome.
        
        Args:
            ticker: Market ticker
            outcome: Outcome (YES or NO)
            
        Returns:
            OrderBook or None
        """
        if ticker in self.order_books and outcome in self.order_books[ticker]:
            return self.order_books[ticker][outcome]
        return None

