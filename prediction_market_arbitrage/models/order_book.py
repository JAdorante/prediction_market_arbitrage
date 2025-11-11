from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator


class PriceLevel(BaseModel):
    price: float
    quantity: int
    timestamp: datetime

    @field_validator("price")
    @classmethod
    def validate_price(cls, v: float):
        if not (0.0 <= v <= 1.0):
            raise ValueError("price must be in range [0.0, 1.0]")
        return v

    @field_validator("quantity")
    @classmethod
    def validate_quantity(cls, v: int):
        if v <= 0:
            raise ValueError("quantity must be positive")
        return v


class OrderBook(BaseModel):
    market_id: str
    venue: Literal["polymarket", "kalshi"]
    outcome: str  # "YES" or "NO"
    bids: List[PriceLevel] = Field(default_factory=list)  # highest price first
    asks: List[PriceLevel] = Field(default_factory=list)  # lowest price first
    last_updated: datetime
    sequence_number: Optional[int] = None

    @model_validator(mode="after")
    def validate_sorts(self) -> "OrderBook":
        if any(p.price < 0.0 or p.price > 1.0 for p in self.bids + self.asks):
            raise ValueError("all prices must be in [0.0, 1.0]")

        if any(p.quantity <= 0 for p in self.bids + self.asks):
            raise ValueError("all quantities must be positive")

        # bids descending
        if any(self.bids[i].price < self.bids[i + 1].price for i in range(len(self.bids) - 1)):
            raise ValueError("bids must be sorted descending by price")
        # asks ascending
        if any(self.asks[i].price > self.asks[i + 1].price for i in range(len(self.asks) - 1)):
            raise ValueError("asks must be sorted ascending by price")
        return self

    def best_bid(self) -> Optional[PriceLevel]:
        return self.bids[0] if self.bids else None

    def best_ask(self) -> Optional[PriceLevel]:
        return self.asks[0] if self.asks else None

    def depth_at_price(self, price: float, side: str) -> int:
        side_u = side.upper()
        if side_u not in {"BUY", "SELL"}:
            raise ValueError("side must be BUY or SELL")

        if side_u == "BUY":
            # How much we can buy at or below the given price from asks
            return sum(level.quantity for level in self.asks if level.price <= price)
        else:
            # How much we can sell at or above the given price to bids
            return sum(level.quantity for level in self.bids if level.price >= price)

    def simulate_fill(self, quantity: int, side: str) -> Optional[dict]:
        if quantity <= 0:
            raise ValueError("quantity must be positive")
        side_u = side.upper()
        if side_u not in {"BUY", "SELL"}:
            raise ValueError("side must be BUY or SELL")

        book = self.asks if side_u == "BUY" else self.bids
        remaining = quantity
        cost = 0.0
        filled = 0

        for level in book:
            take = min(remaining, level.quantity)
            cost += take * level.price
            remaining -= take
            filled += take
            if remaining == 0:
                break

        if filled == 0:
            return None

        average_price = cost / filled
        # slippage proxy: difference from top of book
        top_price = (book[0].price if book else average_price)
        slippage = abs(average_price - top_price)
        return {
            "filled_quantity": filled,
            "average_price": average_price,
            "slippage": slippage,
        }


