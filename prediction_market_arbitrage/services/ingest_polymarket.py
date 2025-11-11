"""
Polymarket data ingestion service.

This module provides REST and WebSocket clients for fetching market metadata
and streaming order book data from Polymarket's Gamma API and CLOB API.

Usage:
    service = PolymarketIngestService()
    await service.start()
    markets = service.get_markets()
    order_book = service.get_order_book(market_id="...", outcome="YES")
    await service.stop()
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from enum import Enum
from typing import Any, AsyncGenerator, Dict, List, Optional, Tuple

import aiohttp
import websockets
from websockets.client import WebSocketClientProtocol

from models.market import Market
from models.order_book import OrderBook, PriceLevel
from utils.config_loader import get_config
from utils.logger import get_logger


class ConnectionState(Enum):
    """WebSocket connection state."""

    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    RECONNECTING = "reconnecting"


class PolymarketRESTClient:
    """REST client for Polymarket Gamma API and CLOB API."""

    def __init__(
        self,
        gamma_base_url: str = "https://gamma-api.polymarket.com",
        clob_base_url: str = "https://clob.polymarket.com",
    ):
        self.gamma_base_url = gamma_base_url
        self.clob_base_url = clob_base_url
        self.session: Optional[aiohttp.ClientSession] = None
        self.logger = get_logger("polymarket.rest")
        self._request_delay = get_config("rate_limiting.api_request_delay", 0.5)

    async def __aenter__(self):
        """Async context manager entry."""
        self.session = aiohttp.ClientSession()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit."""
        if self.session:
            await self.session.close()

    async def _request_with_retry(
        self,
        method: str,
        url: str,
        max_retries: int = 3,
        **kwargs,
    ) -> dict:
        """Make HTTP request with exponential backoff retry logic.
        
        Returns:
            Parsed JSON response data
        """
        attempt = 0
        while attempt < max_retries:
            try:
                await asyncio.sleep(self._request_delay)
                async with self.session.request(method, url, **kwargs) as response:
                    if response.status < 400:
                        # Read response data inside context manager to avoid connection closed error
                        data = await response.json()
                        return data
                    if response.status < 500:
                        # 4xx errors don't retry
                        response.raise_for_status()
                    # 5xx errors retry
                    attempt += 1
                    if attempt < max_retries:
                        delay = _exponential_backoff(attempt)
                        self.logger.warning(
                            f"Server error {response.status} on {url}, retrying in {delay}s (attempt {attempt}/{max_retries})"
                        )
                        await asyncio.sleep(delay)
                    else:
                        response.raise_for_status()
            except aiohttp.ClientError as e:
                attempt += 1
                if attempt < max_retries:
                    delay = _exponential_backoff(attempt)
                    self.logger.warning(
                        f"Request error on {url}: {e}, retrying in {delay}s (attempt {attempt}/{max_retries})"
                    )
                    await asyncio.sleep(delay)
                else:
                    raise
        raise RuntimeError(f"Failed to make request after {max_retries} attempts")

    async def fetch_active_markets(self) -> List[Market]:
        """
        Fetch active markets from Gamma API.

        Returns:
            List of Market models parsed from API response.
        """
        url = f"{self.gamma_base_url}/markets"
        params = {"closed": "false"}

        self.logger.info(f"Fetching active markets from {url}")
        data = await self._request_with_retry("GET", url, params=params)

        markets = []
        for raw_market in data:
            try:
                market = _parse_gamma_market_to_model(raw_market)
                markets.append(market)
            except Exception as e:
                self.logger.error(f"Failed to parse market {raw_market.get('id', 'unknown')}: {e}")
                continue

        self.logger.info(f"Successfully fetched {len(markets)} active markets")
        return markets

    async def fetch_order_book(self, token_id: str, market_id: str, outcome: str) -> OrderBook:
        """
        Fetch order book snapshot for a specific token.

        Args:
            token_id: Polymarket token ID for the outcome
            market_id: Market ID for the OrderBook model
            outcome: Outcome string ("YES" or "NO")

        Returns:
            OrderBook model parsed from API response.
        """
        url = f"{self.clob_base_url}/book"
        params = {"token_id": token_id}

        self.logger.debug(f"Fetching order book for token_id={token_id}")
        data = await self._request_with_retry("GET", url, params=params)

        return _parse_clob_book_to_model(data, market_id, outcome)

    async def fetch_multiple_order_books(
        self, token_ids: List[str], market_outcomes: Dict[str, Tuple[str, str]]
    ) -> Dict[str, OrderBook]:
        """
        Fetch multiple order books via batch endpoint.

        Args:
            token_ids: List of token IDs to fetch
            market_outcomes: Dict mapping token_id to (market_id, outcome) tuple

        Returns:
            Dict mapping token_id to OrderBook instances.
        """
        url = f"{self.clob_base_url}/books"
        payload = {"token_ids": token_ids}

        self.logger.debug(f"Fetching {len(token_ids)} order books via batch endpoint")
        data = await self._request_with_retry("POST", url, json=payload)

        order_books = {}
        for token_id in token_ids:
            if token_id in data:
                try:
                    market_id, outcome = market_outcomes[token_id]
                    order_book = _parse_clob_book_to_model(data[token_id], market_id, outcome)
                    order_books[token_id] = order_book
                except Exception as e:
                    self.logger.error(f"Failed to parse order book for token_id={token_id}: {e}")
                    continue

        return order_books


class PolymarketWebSocketClient:
    """WebSocket client for Polymarket CLOB real-time order book streaming."""

    def __init__(self, ws_url: str = "wss://ws-subscriptions-clob.polymarket.com/ws"):
        self.ws_url = ws_url
        self.websocket: Optional[WebSocketClientProtocol] = None
        self.state = ConnectionState.DISCONNECTED
        self.logger = get_logger("polymarket.websocket")
        self._subscribed_asset_ids: List[str] = []
        self._reconnect_attempt = 0

    async def connect(self, max_retries: int = 5) -> bool:
        """
        Establish WebSocket connection with automatic reconnection.
        
        Args:
            max_retries: Maximum number of connection attempts (0 = infinite)
            
        Returns:
            True if connected successfully, False otherwise
        """
        attempt = 0
        while max_retries == 0 or attempt < max_retries:
            try:
                self.state = ConnectionState.CONNECTING
                self.logger.info(f"Connecting to WebSocket at {self.ws_url}")
                self.websocket = await websockets.connect(self.ws_url)
                self.state = ConnectionState.CONNECTED
                self._reconnect_attempt = 0
                self.logger.info("WebSocket connected successfully")

                # Re-subscribe to previously subscribed assets
                if self._subscribed_asset_ids:
                    await self.subscribe_to_markets(self._subscribed_asset_ids)

                return True
            except Exception as e:
                self.state = ConnectionState.RECONNECTING
                attempt += 1
                self._reconnect_attempt = attempt
                
                if max_retries > 0 and attempt >= max_retries:
                    self.logger.error(f"WebSocket connection failed after {max_retries} attempts: {e}")
                    self.state = ConnectionState.DISCONNECTED
                    return False
                    
                delay = _exponential_backoff(attempt, base=1.0, max_delay=60.0)
                self.logger.warning(
                    f"WebSocket connection failed: {e}, retrying in {delay}s (attempt {attempt}{'/' + str(max_retries) if max_retries > 0 else ''})"
                )
                await asyncio.sleep(delay)
        
        return False

    async def subscribe_to_markets(self, asset_ids: List[str]) -> None:
        """
        Subscribe to MARKET channel for specified asset IDs.

        Args:
            asset_ids: List of asset IDs (token IDs) to subscribe to.
        """
        if not self.websocket or self.state != ConnectionState.CONNECTED:
            raise RuntimeError("WebSocket not connected")

        subscription_msg = {"type": "MARKET", "asset_ids": asset_ids}
        await self.websocket.send(json.dumps(subscription_msg))
        self._subscribed_asset_ids = asset_ids.copy()
        self.logger.info(f"Subscribed to {len(asset_ids)} assets: {asset_ids[:5]}..." if len(asset_ids) > 5 else f"Subscribed to {len(asset_ids)} assets")

    async def listen(self) -> AsyncGenerator[OrderBook, None]:
        """
        Listen for WebSocket messages and yield parsed OrderBook updates.

        Yields:
            OrderBook instances parsed from book messages.
        """
        if not self.websocket:
            raise RuntimeError("WebSocket not connected")

        while True:
            try:
                message = await self.websocket.recv()
                data = json.loads(message)

                msg_type = data.get("type")
                if msg_type == "book":
                    try:
                        order_book = _parse_websocket_book_message(data)
                        yield order_book
                    except Exception as e:
                        self.logger.error(f"Failed to parse book message: {e}, data={data}")
                elif msg_type == "price_change":
                    # Update internal cache, optionally yield if needed
                    self.logger.debug(f"Price change message: {data}")
                elif msg_type == "tick_size_change":
                    self.logger.debug(f"Tick size change: {data}")
                elif msg_type == "last_trade_price":
                    self.logger.debug(f"Last trade price: {data}")
                else:
                    self.logger.debug(f"Unknown message type: {msg_type}, data={data}")

            except websockets.exceptions.ConnectionClosed:
                self.logger.warning("WebSocket connection closed, attempting reconnect")
                self.state = ConnectionState.DISCONNECTED
                await self.connect()
            except Exception as e:
                self.logger.error(f"Error processing WebSocket message: {e}", exc_info=True)
                await asyncio.sleep(1)

    async def close(self) -> None:
        """Gracefully close WebSocket connection."""
        if self.websocket:
            try:
                # Unsubscribe if needed
                if self._subscribed_asset_ids:
                    unsubscribe_msg = {"type": "UNSUBSCRIBE", "assets_ids": self._subscribed_asset_ids}
                    await self.websocket.send(json.dumps(unsubscribe_msg))
                await self.websocket.close()
            except Exception as e:
                self.logger.error(f"Error closing WebSocket: {e}")
            finally:
                self.websocket = None
                self.state = ConnectionState.DISCONNECTED
                self.logger.info("WebSocket closed")


class PolymarketIngestService:
    """Coordinator service managing REST and WebSocket clients for Polymarket data ingestion."""

    def __init__(self):
        self.rest_client = PolymarketRESTClient()
        self.ws_client = PolymarketWebSocketClient()
        self.logger = get_logger("polymarket.service")
        self._markets_cache: Dict[str, Market] = {}
        self._order_books_cache: Dict[Tuple[str, str], OrderBook] = {}  # (market_id, outcome) -> OrderBook
        self._token_to_market_outcome: Dict[str, Tuple[str, str]] = {}  # token_id -> (market_id, outcome)
        self._running = False
        self._background_tasks: List[asyncio.Task] = []
        self._market_poll_interval = get_config("rate_limiting.market_poll_interval", 5)

    async def start(self) -> None:
        """
        Start the ingestion service.

        This method:
        1. Initializes REST client session
        2. Fetches initial market list
        3. Extracts token IDs and fetches initial order book snapshots
        4. Connects WebSocket client and subscribes to all token IDs
        5. Starts background tasks for market polling and WebSocket processing
        """
        if self._running:
            self.logger.warning("Service already running")
            return

        self.logger.info("Starting Polymarket ingestion service")
        self._running = True

        # Initialize REST client session
        await self.rest_client.__aenter__()

        try:
            # Fetch initial markets
            markets = await self.rest_client.fetch_active_markets()
            if not markets:
                self.logger.warning("No active markets found")
                self._running = False
                await self.rest_client.__aexit__(None, None, None)
                return

            # Cache markets and extract token IDs
            for market in markets:
                self._markets_cache[market.id] = market

            # Extract token IDs from market metadata with hardened extraction
            token_ids = []
            failed_extractions = []
            
            for market in markets:
                extracted = False
                
                # Try multiple extraction strategies
                # Strategy 0: clobTokenIds array (most common in actual API)
                if "clobTokenIds" in market.metadata:
                    clob_tokens = market.metadata["clobTokenIds"]
                    if clob_tokens and isinstance(clob_tokens, list) and len(clob_tokens) > 0:
                        for outcome_idx, token_id in enumerate(clob_tokens):
                            if token_id and str(token_id).strip():  # Check token_id is not empty/null
                                outcome = market.outcomes[outcome_idx] if outcome_idx < len(market.outcomes) else "YES"
                                token_ids.append(str(token_id))
                                self._token_to_market_outcome[str(token_id)] = (market.id, outcome)
                                extracted = True
                
                # Strategy 1: token_ids array in metadata
                if not extracted and "token_ids" in market.metadata and isinstance(market.metadata["token_ids"], list):
                    for outcome_idx, token_id in enumerate(market.metadata["token_ids"]):
                        if token_id:
                            outcome = market.outcomes[outcome_idx] if outcome_idx < len(market.outcomes) else "YES"
                            token_ids.append(str(token_id))
                            self._token_to_market_outcome[str(token_id)] = (market.id, outcome)
                            extracted = True
                
                # Strategy 2: tokens array in metadata
                if not extracted and "tokens" in market.metadata and isinstance(market.metadata["tokens"], list):
                    for token_info in market.metadata["tokens"]:
                        if isinstance(token_info, dict):
                            token_id = token_info.get("token_id") or token_info.get("id") or token_info.get("tokenId")
                            outcome = token_info.get("outcome") or token_info.get("side", "YES")
                            if token_id:
                                token_ids.append(str(token_id))
                                self._token_to_market_outcome[str(token_id)] = (market.id, outcome)
                                extracted = True
                
                # Strategy 3: outcomes array with token_id field
                if not extracted and hasattr(market.metadata, "get"):
                    outcomes_data = market.metadata.get("outcomes")
                    if outcomes_data and isinstance(outcomes_data, list):
                        for outcome_data in outcomes_data:
                            if isinstance(outcome_data, dict):
                                token_id = outcome_data.get("token_id") or outcome_data.get("tokenId")
                                outcome_name = outcome_data.get("name") or outcome_data.get("outcome", "YES")
                                if token_id:
                                    token_ids.append(str(token_id))
                                    self._token_to_market_outcome[str(token_id)] = (market.id, outcome_name)
                                    extracted = True
                
                # If extraction failed, log for debugging with clobTokenIds value
                if not extracted:
                    clob_token_value = market.metadata.get("clobTokenIds", "NOT_FOUND") if isinstance(market.metadata, dict) else "METADATA_NOT_DICT"
                    failed_extractions.append({
                        "market_id": market.id,
                        "title": market.title[:50],
                        "metadata_keys": list(market.metadata.keys()) if isinstance(market.metadata, dict) else [],
                        "clobTokenIds_value": clob_token_value
                    })

            if not token_ids:
                self.logger.error(
                    f"No token IDs extracted from {len(markets)} markets. "
                    f"Failed extractions: {len(failed_extractions)}"
                )
                # Log sample of failed extractions for debugging
                for sample in failed_extractions[:3]:
                    self.logger.error(
                        f"  Sample failed extraction - Market: {sample['market_id']} | "
                        f"Title: {sample['title']} | "
                        f"Metadata keys: {sample['metadata_keys'][:10]}... | "
                        f"clobTokenIds: {sample.get('clobTokenIds_value', 'N/A')}"
                    )
                self.logger.warning("Order book ingestion will be unavailable without token IDs")
            else:
                self.logger.info(
                    f"Extracted {len(token_ids)} token IDs from {len(markets)} markets "
                    f"({len(failed_extractions)} failed)"
                )

            # Fetch initial order book snapshots
            if token_ids:
                self.logger.info(f"Fetching initial order books for {len(token_ids)} tokens")
                order_books = await self.rest_client.fetch_multiple_order_books(
                    token_ids, self._token_to_market_outcome
                )
                for token_id, order_book in order_books.items():
                    market_id, outcome = self._token_to_market_outcome[token_id]
                    self._order_books_cache[(market_id, outcome)] = order_book

            # Try to connect WebSocket (non-fatal if it fails)
            ws_connected = await self.ws_client.connect(max_retries=3)
            if ws_connected and token_ids:
                try:
                    await self.ws_client.subscribe_to_markets(token_ids)
                    self.logger.info("WebSocket streaming enabled")
                except Exception as e:
                    self.logger.warning(f"Failed to subscribe to WebSocket: {e}")
                    ws_connected = False
            
            if not ws_connected:
                self.logger.warning("WebSocket unavailable - using REST polling only")

            # Start background tasks
            self._background_tasks.append(asyncio.create_task(self._refresh_markets_loop()))
            if ws_connected:
                self._background_tasks.append(asyncio.create_task(self._process_websocket_stream()))

            self.logger.info("Polymarket ingestion service started successfully")

        except Exception as e:
            self.logger.error(f"Error starting service: {e}", exc_info=True)
            await self.stop()
            raise

    async def stop(self) -> None:
        """Stop the ingestion service and clean up resources."""
        if not self._running:
            return

        self.logger.info("Stopping Polymarket ingestion service")
        self._running = False

        # Cancel background tasks
        for task in self._background_tasks:
            task.cancel()
        if self._background_tasks:
            await asyncio.gather(*self._background_tasks, return_exceptions=True)
        self._background_tasks.clear()

        # Close WebSocket
        await self.ws_client.close()

        # Close REST session
        await self.rest_client.__aexit__(None, None, None)

        self.logger.info("Polymarket ingestion service stopped")

    def get_markets(self) -> List[Market]:
        """
        Get cached list of markets.

        Returns:
            List of Market objects from cache.
        """
        return list(self._markets_cache.values())

    def get_order_book(self, market_id: str, outcome: str) -> Optional[OrderBook]:
        """
        Get latest order book from cache.

        Args:
            market_id: Market ID
            outcome: Outcome string ("YES" or "NO")

        Returns:
            OrderBook instance if available, None otherwise.
        """
        return self._order_books_cache.get((market_id, outcome))

    async def _refresh_markets_loop(self) -> None:
        """Background task that periodically polls for market updates."""
        while self._running:
            try:
                await asyncio.sleep(self._market_poll_interval)
                if not self._running:
                    break

                markets = await self.rest_client.fetch_active_markets()
                updated_count = 0
                new_count = 0

                for market in markets:
                    if market.id in self._markets_cache:
                        self._markets_cache[market.id] = market
                        updated_count += 1
                    else:
                        self._markets_cache[market.id] = market
                        new_count += 1

                if updated_count > 0 or new_count > 0:
                    self.logger.info(f"Market cache updated: {updated_count} updated, {new_count} new")

            except asyncio.CancelledError:
                break
            except Exception as e:
                self.logger.error(f"Error in market refresh loop: {e}", exc_info=True)
                await asyncio.sleep(self._market_poll_interval)

    async def _process_websocket_stream(self) -> None:
        """Background task that processes WebSocket messages and updates order book cache."""
        while self._running:
            try:
                async for order_book in self.ws_client.listen():
                    if not self._running:
                        break
                    key = (order_book.market_id, order_book.outcome)
                    self._order_books_cache[key] = order_book
                    self.logger.debug(f"Updated order book cache for {order_book.market_id}/{order_book.outcome}")

            except asyncio.CancelledError:
                break
            except Exception as e:
                self.logger.error(f"Error in WebSocket stream processing: {e}", exc_info=True)
                if self._running:
                    await asyncio.sleep(1)


# Helper functions


def _parse_gamma_market_to_model(raw: dict) -> Market:
    """
    Convert Gamma API market response to Market model.

    Args:
        raw: Raw market dict from Gamma API

    Returns:
        Market model instance
    """
    market_id = raw.get("id") or raw.get("slug") or raw.get("market_id")
    if not market_id:
        raise ValueError("Market ID not found in response")

    # Parse datetime fields
    created_at_str = raw.get("startDate") or raw.get("created_at") or raw.get("createdAt")
    if created_at_str:
        if isinstance(created_at_str, str):
            created_at = datetime.fromisoformat(created_at_str.replace("Z", "+00:00"))
        else:
            created_at = datetime.fromtimestamp(created_at_str, tz=timezone.utc)
    else:
        created_at = datetime.now(timezone.utc)

    resolution_time_str = raw.get("endDate") or raw.get("resolution_time") or raw.get("resolutionTime")
    resolution_time = None
    if resolution_time_str:
        if isinstance(resolution_time_str, str):
            resolution_time = datetime.fromisoformat(resolution_time_str.replace("Z", "+00:00"))
        else:
            resolution_time = datetime.fromtimestamp(resolution_time_str, tz=timezone.utc)

    # Extract outcomes
    outcomes_raw = raw.get("outcomes", [])
    if isinstance(outcomes_raw, list) and len(outcomes_raw) >= 2:
        outcomes = [str(o.get("name", o) if isinstance(o, dict) else o) for o in outcomes_raw]
    else:
        outcomes = ["YES", "NO"]

    # Normalize binary outcomes
    is_binary = len(outcomes) == 2
    if is_binary:
        outcomes = ["YES", "NO"]

    return Market(
        id=market_id,
        venue="polymarket",
        title=raw.get("question") or raw.get("title") or market_id,
        description=raw.get("description"),
        resolution_source=raw.get("resolutionSource") or raw.get("resolution_source") or "Polymarket",
        resolution_time=resolution_time,
        created_at=created_at,
        is_active=not raw.get("closed", False),
        is_binary=is_binary,
        outcomes=outcomes,
        metadata=raw,
    )


def _parse_clob_book_to_model(raw: dict, market_id: str, outcome: str) -> OrderBook:
    """
    Convert CLOB API book response to OrderBook model.

    Args:
        raw: Raw book dict from CLOB API
        market_id: Market ID for the OrderBook
        outcome: Outcome string ("YES" or "NO")

    Returns:
        OrderBook model instance
    """
    bids_raw = raw.get("bids", [])
    asks_raw = raw.get("asks", [])

    now = datetime.now(timezone.utc)

    # Parse bids (descending order required)
    bids = []
    for level in bids_raw:
        price = float(level[0] if isinstance(level, list) else level.get("price", 0))
        quantity = int(level[1] if isinstance(level, list) else level.get("quantity", 0))
        timestamp = now  # CLOB API may not provide timestamps per level
        if isinstance(level, dict) and "timestamp" in level:
            ts = level["timestamp"]
            if isinstance(ts, str):
                timestamp = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            elif isinstance(ts, (int, float)):
                timestamp = datetime.fromtimestamp(ts, tz=timezone.utc)
        bids.append(PriceLevel(price=price, quantity=quantity, timestamp=timestamp))

    # Parse asks (ascending order required)
    asks = []
    for level in asks_raw:
        price = float(level[0] if isinstance(level, list) else level.get("price", 0))
        quantity = int(level[1] if isinstance(level, list) else level.get("quantity", 0))
        timestamp = now
        if isinstance(level, dict) and "timestamp" in level:
            ts = level["timestamp"]
            if isinstance(ts, str):
                timestamp = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            elif isinstance(ts, (int, float)):
                timestamp = datetime.fromtimestamp(ts, tz=timezone.utc)
        asks.append(PriceLevel(price=price, quantity=quantity, timestamp=timestamp))

    # Sort bids descending, asks ascending
    bids.sort(key=lambda x: x.price, reverse=True)
    asks.sort(key=lambda x: x.price)

    sequence_number = raw.get("sequence_number") or raw.get("sequenceNumber")

    return OrderBook(
        market_id=market_id,
        venue="polymarket",
        outcome=outcome,
        bids=bids,
        asks=asks,
        last_updated=now,
        sequence_number=sequence_number,
    )


def _parse_websocket_book_message(msg: dict) -> OrderBook:
    """
    Parse WebSocket book message to OrderBook model.

    Args:
        msg: WebSocket message dict containing book data

    Returns:
        OrderBook model instance
    """
    # Extract market_id and outcome from message
    # Adjust based on actual WebSocket message structure
    asset_id = msg.get("asset_id") or msg.get("token_id")
    market_id = msg.get("market_id") or asset_id  # May need to map from asset_id
    outcome = msg.get("outcome") or "YES"

    payload = msg.get("payload") or msg.get("data") or msg

    return _parse_clob_book_to_model(payload, market_id, outcome)


def _exponential_backoff(attempt: int, base: float = 1.0, max_delay: float = 60.0) -> float:
    """
    Calculate exponential backoff delay for retries.

    Args:
        attempt: Retry attempt number (1-indexed)
        base: Base delay in seconds
        max_delay: Maximum delay in seconds

    Returns:
        Delay in seconds
    """
    delay = base * (2 ** (attempt - 1))
    return min(delay, max_delay)


# Module-level exports
__all__ = ["PolymarketIngestService", "PolymarketRESTClient", "PolymarketWebSocketClient"]

