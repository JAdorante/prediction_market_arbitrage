"""
Database Service

Handles SQLite persistence for markets, matched pairs, trades, and order books.
"""

import json
import aiosqlite
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Dict, Any

from models.market import Market, MarketMetadata
from models.matched_pair import MatchedPair, OutcomeMapping
from models.trade import Trade
from models.order_book import OrderBook, PriceLevel as BookOrder
from utils.logger import get_logger
from utils.config_loader import get_config


class DatabaseService:
    """
    Manages SQLite database for persistence.
    """
    
    def __init__(self, db_path: Optional[str] = None):
        self.logger = get_logger("database")
        
        # Get database path from config
        if not db_path:
            db_path = get_config("storage.database_path", "data/arbitrage.db")
        
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        
        self.connection: Optional[aiosqlite.Connection] = None
        
        self.logger.info(f"Database service initialized (path: {self.db_path})")
    
    async def connect(self):
        """Establish database connection."""
        if not self.connection:
            self.connection = await aiosqlite.connect(str(self.db_path))
            self.connection.row_factory = aiosqlite.Row
            self.logger.info("Database connected")
    
    async def close(self):
        """Close database connection."""
        if self.connection:
            await self.connection.close()
            self.connection = None
            self.logger.info("Database closed")
    
    async def initialize_schema(self):
        """Create database tables if they don't exist."""
        await self.connect()
        
        self.logger.info("Initializing database schema")
        
        # Markets table
        await self.connection.execute("""
            CREATE TABLE IF NOT EXISTS markets (
                id TEXT PRIMARY KEY,
                venue TEXT NOT NULL,
                title TEXT NOT NULL,
                description TEXT,
                resolution_source TEXT,
                resolution_time TIMESTAMP,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                is_active BOOLEAN DEFAULT 1,
                is_binary BOOLEAN DEFAULT 1,
                metadata_json TEXT
            )
        """)
        
        # Matched pairs table
        await self.connection.execute("""
            CREATE TABLE IF NOT EXISTS matched_pairs (
                id TEXT PRIMARY KEY,
                market_a_id TEXT NOT NULL,
                market_b_id TEXT NOT NULL,
                venue_a TEXT NOT NULL,
                venue_b TEXT NOT NULL,
                title_a TEXT NOT NULL,
                title_b TEXT NOT NULL,
                similarity_score REAL NOT NULL,
                resolution_source TEXT,
                resolution_time TIMESTAMP,
                outcome_mapping_json TEXT,
                is_active BOOLEAN DEFAULT 1,
                is_allowlisted BOOLEAN DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_checked_at TIMESTAMP,
                metadata_json TEXT
            )
        """)
        
        # Trades table
        await self.connection.execute("""
            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                pair_id TEXT NOT NULL,
                order_id TEXT NOT NULL,
                market_id TEXT NOT NULL,
                venue TEXT NOT NULL,
                outcome TEXT NOT NULL,
                side TEXT NOT NULL,
                price REAL NOT NULL,
                quantity INTEGER NOT NULL,
                fees REAL DEFAULT 0,
                gross_pnl REAL,
                net_pnl REAL,
                is_paper_trade BOOLEAN DEFAULT 1,
                executed_at TIMESTAMP NOT NULL,
                settled_at TIMESTAMP,
                settlement_value REAL
            )
        """)
        
        # Order book snapshots table
        await self.connection.execute("""
            CREATE TABLE IF NOT EXISTS order_books_snapshot (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                market_id TEXT NOT NULL,
                venue TEXT NOT NULL,
                outcome TEXT NOT NULL,
                snapshot_json TEXT NOT NULL,
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        
        # Create indexes
        await self.connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_trades_pair_id ON trades(pair_id)"
        )
        await self.connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_trades_market_id ON trades(market_id)"
        )
        await self.connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_trades_venue ON trades(venue)"
        )
        await self.connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_trades_executed_at ON trades(executed_at)"
        )
        await self.connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_trades_settled_at ON trades(settled_at)"
        )
        await self.connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_matched_pairs_active ON matched_pairs(is_active)"
        )
        
        await self.connection.commit()
        
        self.logger.info("Database schema initialized")
    
    async def save_market(self, market: Market):
        """
        Save or update a market.
        
        Args:
            market: Market to save
        """
        await self.connect()
        
        metadata_json = json.dumps(market.metadata.dict()) if market.metadata else None
        
        await self.connection.execute("""
            INSERT OR REPLACE INTO markets (
                id, venue, title, description, resolution_source, resolution_time,
                is_active, is_binary, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            market.id,
            market.venue,
            market.title,
            market.description,
            market.resolution_source,
            market.resolution_time,
            True,
            market.is_binary,
            metadata_json
        ))
        
        await self.connection.commit()
    
    async def save_matched_pair(self, pair: MatchedPair):
        """
        Save or update a matched pair.
        
        Args:
            pair: MatchedPair to save
        """
        await self.connect()
        
        # Serialize outcome_mapping (it's already a dict in the schema)
        outcome_mapping_json = json.dumps(pair.outcome_mapping)
        
        await self.connection.execute("""
            INSERT OR REPLACE INTO matched_pairs (
                id, market_a_id, market_b_id, venue_a, venue_b,
                title_a, title_b, similarity_score, resolution_source, resolution_time,
                outcome_mapping_json, is_active, is_allowlisted, last_checked_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            pair.id,
            pair.market_a_id,
            pair.market_b_id,
            pair.venue_a,
            pair.venue_b,
            pair.title_a,
            pair.title_b,
            pair.similarity_score,
            pair.resolution_source,
            pair.resolution_time,
            outcome_mapping_json,
            pair.is_active,
            pair.is_allowlisted,
            datetime.utcnow()
        ))
        
        await self.connection.commit()
    
    async def save_trade(self, trade: Trade) -> Trade:
        """
        Save a trade to the database.
        
        Args:
            trade: Trade to save
            
        Returns:
            Trade with assigned ID
        """
        await self.connect()
        
        # Convert datetimes to ISO strings for SQLite
        executed_at_str = trade.executed_at.isoformat() if isinstance(trade.executed_at, datetime) else trade.executed_at
        settled_at_str = trade.settled_at.isoformat() if isinstance(trade.settled_at, datetime) and trade.settled_at else None
        
        cursor = await self.connection.execute("""
            INSERT INTO trades (
                pair_id, order_id, market_id, venue, outcome, side,
                price, quantity, fees, gross_pnl, net_pnl, is_paper_trade,
                executed_at, settled_at, settlement_value
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            trade.pair_id,
            trade.order_id,
            trade.market_id,
            trade.venue,
            trade.outcome,
            trade.side.value,
            trade.price,
            trade.quantity,
            trade.fees,
            trade.gross_pnl,
            trade.net_pnl,
            trade.is_paper_trade,
            executed_at_str,
            settled_at_str,
            trade.settlement_value
        ))
        
        trade.id = cursor.lastrowid
        
        await self.connection.commit()
        
        return trade
    
    async def get_trades(
        self,
        pair_id: Optional[str] = None,
        is_settled: Optional[bool] = None
    ) -> List[Trade]:
        """
        Query trades with optional filters.
        
        Args:
            pair_id: Filter by pair ID
            is_settled: Filter by settlement status
            
        Returns:
            List of trades
        """
        await self.connect()
        
        query = "SELECT * FROM trades WHERE 1=1"
        params = []
        
        if pair_id is not None:
            query += " AND pair_id = ?"
            params.append(pair_id)
        
        if is_settled is not None:
            if is_settled:
                query += " AND settled_at IS NOT NULL"
            else:
                query += " AND settled_at IS NULL"
        
        query += " ORDER BY executed_at DESC"
        
        cursor = await self.connection.execute(query, params)
        rows = await cursor.fetchall()
        
        trades = []
        for row in rows:
            trade = self._row_to_trade(dict(row))
            trades.append(trade)
        
        return trades
    
    def _row_to_trade(self, row: Dict[str, Any]) -> Trade:
        """Convert database row to Trade object."""
        from models.order import OrderSide
        
        return Trade(
            id=row["id"],
            pair_id=row["pair_id"],
            order_id=row["order_id"],
            market_id=row["market_id"],
            venue=row["venue"],
            outcome=row["outcome"],
            side=OrderSide(row["side"]),
            price=row["price"],
            quantity=row["quantity"],
            fees=row["fees"],
            gross_pnl=row["gross_pnl"],
            net_pnl=row["net_pnl"],
            is_paper_trade=bool(row["is_paper_trade"]),
            executed_at=datetime.fromisoformat(row["executed_at"]) if isinstance(row["executed_at"], str) else row["executed_at"],
            settled_at=datetime.fromisoformat(row["settled_at"]) if row["settled_at"] and isinstance(row["settled_at"], str) else row["settled_at"],
            settlement_value=row["settlement_value"]
        )
    
    async def update_trade_settlement(
        self, trade_id: int, settlement_value: float, settled_at: datetime
    ):
        """
        Update trade settlement information.
        
        Args:
            trade_id: Trade ID
            settlement_value: Settlement value
            settled_at: Settlement timestamp
        """
        await self.connect()
        
        # Convert datetime to ISO string for SQLite
        settled_at_str = settled_at.isoformat() if isinstance(settled_at, datetime) else settled_at
        
        await self.connection.execute("""
            UPDATE trades
            SET settlement_value = ?, settled_at = ?
            WHERE id = ?
        """, (settlement_value, settled_at_str, trade_id))
        
        await self.connection.commit()
    
    async def get_matched_pairs(self, is_active: bool = True) -> List[MatchedPair]:
        """
        Query matched pairs and reconstruct MatchedPair objects.
        
        Args:
            is_active: Filter by active status
            
        Returns:
            List of MatchedPair objects
        """
        await self.connect()
        
        query = "SELECT * FROM matched_pairs WHERE is_active = ?"
        cursor = await self.connection.execute(query, (is_active,))
        rows = await cursor.fetchall()
        
        pairs = []
        for row in rows:
            row_dict = dict(row)
            
            # Fetch market A
            market_a_cursor = await self.connection.execute(
                "SELECT * FROM markets WHERE id = ?", (row_dict["market_a_id"],)
            )
            market_a_row = await market_a_cursor.fetchone()
            
            # Fetch market B
            market_b_cursor = await self.connection.execute(
                "SELECT * FROM markets WHERE id = ?", (row_dict["market_b_id"],)
            )
            market_b_row = await market_b_cursor.fetchone()
            
            if not market_a_row or not market_b_row:
                self.logger.warning(
                    f"Skipping pair {row_dict['id']}: missing market data"
                )
                continue
            
            # Reconstruct Market objects
            market_a = self._row_to_market(dict(market_a_row))
            market_b = self._row_to_market(dict(market_b_row))
            
            # Parse outcome mapping
            outcome_mapping_json = row_dict.get("outcome_mapping_json", "{}")
            outcome_mapping = json.loads(outcome_mapping_json) if outcome_mapping_json else {}
            
            # Parse resolution_time
            resolution_time = None
            if row_dict.get("resolution_time"):
                try:
                    resolution_time = datetime.fromisoformat(row_dict["resolution_time"])
                except Exception:
                    pass
            
            # Create MatchedPair object
            pair = MatchedPair(
                id=row_dict["id"],
                market_a_id=row_dict["market_a_id"],
                market_b_id=row_dict["market_b_id"],
                venue_a=row_dict["venue_a"],
                venue_b=row_dict["venue_b"],
                title_a=market_a.title,
                title_b=market_b.title,
                similarity_score=row_dict["similarity_score"],
                resolution_source=row_dict["resolution_source"],
                resolution_time=resolution_time,
                outcome_mapping=outcome_mapping,
                is_active=bool(row_dict["is_active"]),
                is_allowlisted=bool(row_dict["is_allowlisted"])
            )
            
            # Attach full market objects (not in MatchedPair model, but useful)
            pair.market_a = market_a
            pair.market_b = market_b
            
            pairs.append(pair)
        
        return pairs
    
    def _row_to_market(self, row: Dict[str, Any]) -> Market:
        """Convert database row to Market object."""
        # Parse metadata - handle both dict and JSON string
        metadata_json = row.get("metadata_json")
        metadata = None
        if metadata_json:
            try:
                if isinstance(metadata_json, str):
                    metadata = json.loads(metadata_json)
                else:
                    metadata = metadata_json
            except Exception as e:
                self.logger.warning(f"Failed to parse market metadata: {e}")
        
        # Parse resolution_time
        resolution_time = None
        if row.get("resolution_time"):
            try:
                resolution_time = datetime.fromisoformat(row["resolution_time"]) if isinstance(row["resolution_time"], str) else row["resolution_time"]
            except Exception:
                pass
        
        return Market(
            id=row["id"],
            venue=row["venue"],
            title=row["title"],
            description=row.get("description", ""),
            outcomes=["YES", "NO"],  # Binary markets
            is_binary=bool(row.get("is_binary", True)),
            resolution_source=row.get("resolution_source", ""),
            resolution_time=resolution_time,
            metadata=metadata
        )
    
    async def save_order_book_snapshot(self, order_book: OrderBook):
        """
        Save an order book snapshot for analysis.
        
        Args:
            order_book: OrderBook to save
        """
        await self.connect()
        
        # Serialize order book
        snapshot_data = {
            "bids": [{"price": o.price, "quantity": o.quantity} for o in order_book.bids],
            "asks": [{"price": o.price, "quantity": o.quantity} for o in order_book.asks],
            "last_updated": order_book.last_updated.isoformat() if order_book.last_updated else None
        }
        
        snapshot_json = json.dumps(snapshot_data)
        
        await self.connection.execute("""
            INSERT INTO order_books_snapshot (
                market_id, venue, outcome, snapshot_json
            ) VALUES (?, ?, ?, ?)
        """, (
            order_book.market_id,
            order_book.venue,
            order_book.outcome,
            snapshot_json
        ))
        
        await self.connection.commit()
    
    async def cleanup_old_snapshots(self, days: int = 7):
        """
        Delete order book snapshots older than specified days.
        
        Args:
            days: Number of days to keep
        """
        await self.connect()
        
        await self.connection.execute("""
            DELETE FROM order_books_snapshot
            WHERE timestamp < datetime('now', '-' || ? || ' days')
        """, (days,))
        
        await self.connection.commit()
        
        self.logger.info(f"Cleaned up snapshots older than {days} days")

