from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator


class Trade(BaseModel):
    id: str
    pair_id: Optional[str] = None
    order_id: str
    market_id: str
    venue: Literal["polymarket", "kalshi"]
    outcome: str  # "YES" or "NO"
    side: Literal["BUY", "SELL"]
    price: float
    quantity: int
    fees: float = 0.0
    gross_pnl: Optional[float] = None
    net_pnl: Optional[float] = None
    is_paper_trade: bool = False
    executed_at: datetime = Field(default_factory=datetime.utcnow)
    settled_at: Optional[datetime] = None
    settlement_value: Optional[float] = None  # 0 or 1 per contract

    @field_validator("price")
    @classmethod
    def validate_price(cls, v: float):
        if not (0.0 <= v <= 1.0):
            raise ValueError("price must be in [0.0, 1.0]")
        return v

    @field_validator("fees")
    @classmethod
    def validate_fees(cls, v: float):
        if v < 0:
            raise ValueError("fees must be >= 0")
        return v

    @field_validator("settlement_value")
    @classmethod
    def validate_settlement_value(cls, v: Optional[float]):
        if v is None:
            return v
        if v not in (0, 1, 0.0, 1.0):
            raise ValueError("settlement_value must be 0 or 1")
        return float(v)

    def calculate_gross_pnl(self, current_price: float) -> float:
        if not (0.0 <= current_price <= 1.0):
            raise ValueError("current_price must be in [0.0, 1.0]")
        direction = 1 if self.side == "BUY" else -1
        # unrealized pnl per contract
        per_contract = (current_price - self.price) * direction
        gross = per_contract * self.quantity
        self.gross_pnl = gross
        return gross

    def cost_basis(self) -> float:
        return self.price * self.quantity + self.fees

    def calculate_net_pnl(self) -> Optional[float]:
        # If settled, use settlement value; else use gross_pnl if available
        if self.settlement_value is not None:
            direction = 1 if self.side == "BUY" else -1
            per_contract = (self.settlement_value - self.price) * direction
            realized = per_contract * self.quantity - self.fees
            self.net_pnl = realized
            return realized
        if self.gross_pnl is not None:
            self.net_pnl = self.gross_pnl - self.fees
            return self.net_pnl
        return None


