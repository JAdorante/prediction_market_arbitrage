from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional, TYPE_CHECKING

from pydantic import BaseModel, Field, field_validator, model_validator

if TYPE_CHECKING:
    from models.market import Market


class OutcomeMapping(BaseModel):
    """
    Maps outcomes between two markets for arbitrage purposes.
    """
    market_a_outcomes: List[str]
    market_b_outcomes: List[str]
    mapping: Dict[str, str]  # Maps market_a outcomes to market_b outcomes

    model_config = {
        "frozen": False,
    }


class MatchedPair(BaseModel):
    id: str
    market_a_id: str
    market_b_id: str
    venue_a: Literal["polymarket", "kalshi"]
    venue_b: Literal["polymarket", "kalshi"]
    title_a: str
    title_b: str
    similarity_score: float
    resolution_source: str
    resolution_time: Optional[datetime] = None
    outcome_mapping: Dict[str, str] = Field(default_factory=dict)
    is_active: bool = True
    is_allowlisted: bool = False
    created_at: datetime = Field(default_factory=datetime.utcnow)
    last_checked_at: datetime = Field(default_factory=datetime.utcnow)
    metadata: Dict[str, Any] = Field(default_factory=dict)
    
    # Optional full Market objects attached dynamically (not persisted to DB)
    market_a: Optional["Market"] = Field(default=None, exclude=True)
    market_b: Optional["Market"] = Field(default=None, exclude=True)
    
    model_config = {
        "arbitrary_types_allowed": True,
    }

    @field_validator("similarity_score")
    @classmethod
    def validate_similarity(cls, v: float):
        if not (0.0 <= v <= 1.0):
            raise ValueError("similarity_score must be in [0.0, 1.0]")
        return v

    @field_validator("resolution_source")
    @classmethod
    def validate_resolution_source(cls, v: str):
        if not v or not v.strip():
            raise ValueError("resolution_source must be a non-empty string")
        return v

    @model_validator(mode="after")
    def validate_pair(self) -> "MatchedPair":
        if self.venue_a == self.venue_b:
            raise ValueError("venue_a and venue_b must be different")
        norm_keys = {k.upper() for k in self.outcome_mapping.keys()}
        norm_vals = {str(v).upper() for v in self.outcome_mapping.values()}
        required = {"YES", "NO"}
        if not required.issubset(norm_keys) or not required.issubset(norm_vals):
            raise ValueError("outcome_mapping must map YES and NO between venues")
        return self

    def validate_resolution_match(self) -> bool:
        # Basic check: same non-empty resolution source and optional time present
        return bool(self.resolution_source and (self.resolution_time is None or self.resolution_time > self.created_at))

    def get_side_mapping(self, venue: str, outcome: str) -> str:
        # Given a venue outcome, return the mapped outcome on the other venue
        # Here we assume mapping is keyed by YES/NO and values are YES/NO
        key = outcome.upper()
        if key not in self.outcome_mapping:
            raise KeyError(f"No mapping found for outcome {outcome}")
        return str(self.outcome_mapping[key]).upper()


