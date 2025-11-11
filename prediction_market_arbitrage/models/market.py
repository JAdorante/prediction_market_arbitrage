from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator


class MarketMetadata(BaseModel):
    """
    Structured metadata for market information (volume, liquidity, prices, etc.)
    """
    volume: float = 0.0
    liquidity: float = 0.0
    outcome_prices: Dict[str, float] = Field(default_factory=dict)
    extra: Dict[str, Any] = Field(default_factory=dict)

    model_config = {
        "frozen": False,
    }


class Market(BaseModel):
    id: str
    venue: Literal["polymarket", "kalshi"]
    title: str
    description: Optional[str] = None
    resolution_source: Optional[str] = None
    resolution_time: Optional[datetime] = None
    created_at: datetime
    is_active: bool = True
    is_binary: bool = True
    outcomes: List[str] = Field(default_factory=lambda: ["YES", "NO"])  # for binary markets
    metadata: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("outcomes")
    @classmethod
    def validate_outcomes(cls, v: List[str], info):
        if len(v) < 2:
            raise ValueError("outcomes must contain at least two entries")
        return v

    @model_validator(mode="after")
    def validate_binary_and_resolution(self) -> "Market":
        # Normalize datetime objects to UTC-aware for comparison
        now_utc = datetime.now(timezone.utc)
        
        # Ensure created_at is UTC-aware
        if self.created_at.tzinfo is None:
            created_at_utc = self.created_at.replace(tzinfo=timezone.utc)
        else:
            created_at_utc = self.created_at.astimezone(timezone.utc)
        
        # resolution_time must be in the future if provided and market is active
        if self.resolution_time is not None:
            # Ensure resolution_time is UTC-aware
            if self.resolution_time.tzinfo is None:
                resolution_time_utc = self.resolution_time.replace(tzinfo=timezone.utc)
            else:
                resolution_time_utc = self.resolution_time.astimezone(timezone.utc)
            
            if resolution_time_utc <= created_at_utc:
                raise ValueError("resolution_time must be after created_at")
            
            # Auto-correct: if resolution_time is in the past, market should not be active
            # (some APIs may incorrectly report expired markets as active)
            if self.is_active and resolution_time_utc <= now_utc:
                self.is_active = False

        # binary markets must be exactly ["YES", "NO"]
        if self.is_binary:
            normalized = [o.upper() for o in self.outcomes]
            if normalized != ["YES", "NO"]:
                raise ValueError("binary markets must have outcomes [\"YES\", \"NO\"]")
        return self

    model_config = {
        "json_schema_extra": {
            "description": "Prediction market representation across venues",
            "examples": [
                {
                    "id": "pmkt-abc123",
                    "venue": "polymarket",
                    "title": "Will CPI YoY exceed 3.5% in December 2025?",
                    "created_at": "2025-10-30T12:00:00Z",
                    "is_active": True,
                    "is_binary": True,
                    "outcomes": ["YES", "NO"],
                    "metadata": {},
                }
            ],
        },
        "frozen": False,
    }


