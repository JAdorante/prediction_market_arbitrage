from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator


OrderSide = Literal["BUY", "SELL"]
OrderType = Literal["MARKET", "LIMIT", "IOC"]
OrderStatus = Literal["PENDING", "SUBMITTED", "FILLED", "PARTIAL", "CANCELLED", "FAILED"]
Venue = Literal["polymarket", "kalshi"]


class Order(BaseModel):
    id: Optional[str] = None
    market_id: str
    venue: Venue
    outcome: str  # "YES" or "NO"
    side: OrderSide
    order_type: OrderType
    price: Optional[float] = None  # None for market orders
    quantity: int
    filled_quantity: int = 0
    average_fill_price: Optional[float] = None
    status: OrderStatus = "PENDING"
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: Optional[datetime] = None
    error_message: Optional[str] = None

    def is_complete(self) -> bool:
        return self.status in {"FILLED", "CANCELLED", "FAILED"}

    def remaining_quantity(self) -> int:
        return max(0, self.quantity - self.filled_quantity)

    @field_validator("price")
    @classmethod
    def validate_price(cls, v: Optional[float]):
        if v is None:
            return v
        if not (0.0 <= v <= 1.0):
            raise ValueError("price must be in [0.0, 1.0]")
        return v

    @field_validator("filled_quantity")
    @classmethod
    def validate_filled_quantity(cls, v: int, info):
        quantity = info.data.get("quantity", 0)
        if v < 0 or v > quantity:
            raise ValueError("filled_quantity must be between 0 and quantity")
        return v

    @field_validator("outcome")
    @classmethod
    def normalize_outcome(cls, v: str, info):
        # Normalize outcome to uppercase for consistency
        normalized = v.upper()
        if normalized not in {"YES", "NO"}:
            raise ValueError(f"outcome must be 'YES' or 'NO', got '{v}'")
        return normalized

    @model_validator(mode="after")
    def validate_kalshi_side_mapping(self) -> "Order":
        # Validate Kalshi-specific side/outcome consistency
        if self.venue == "kalshi":
            # For Kalshi, side and outcome combinations should be consistent
            # BUY YES / SELL NO means buying/selling the affirmative outcome
            # BUY NO / SELL YES means buying/selling the negative outcome
            # Both combinations are valid, outcome is already normalized by field_validator
            if self.outcome not in {"YES", "NO"}:
                raise ValueError(f"Kalshi orders must have outcome 'YES' or 'NO', got '{self.outcome}'")
        return self


