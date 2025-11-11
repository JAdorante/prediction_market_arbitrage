"""
Market Matcher Service

Uses NLP embeddings (sentence-transformers) to match similar markets across
Polymarket and Kalshi venues. Implements rule-based filters for resolution
source, time windows, and allowlist categories.
"""

import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Dict, Optional, Set, Tuple
import numpy as np

from sentence_transformers import SentenceTransformer

from models.market import Market
from models.matched_pair import MatchedPair, OutcomeMapping
from utils.logger import get_logger
from utils.config_loader import get_config


class MarketMatcher:
    """
    Matches markets across venues using NLP embeddings and rule-based filters.
    """
    
    def __init__(self, model_name: Optional[str] = None, allowlist_path: Optional[str] = None):
        self.logger = get_logger("matcher")
        
        # Store model name for lazy loading
        if not model_name:
            model_name = get_config("matching.embedding_model", "all-MiniLM-L6-v2")
        self.model_name = model_name
        self.model: Optional[SentenceTransformer] = None  # Lazy-loaded
        
        # Load allowlist
        if not allowlist_path:
            allowlist_path = get_config("matching.allowlist_path", "data/allowlist.json")
        self.allowlist = self._load_allowlist(allowlist_path)
        
        # Config
        self.similarity_threshold = get_config("matching.similarity_threshold", 0.75)
        self.max_pairs_per_market = get_config("matching.max_pairs_per_market", 3)
        self.require_resolution_source_match = get_config(
            "matching.require_resolution_source_match", True
        )
        
        # Embedding cache
        self._embedding_cache: Dict[str, np.ndarray] = {}
        
        self.logger.info(
            f"Matcher initialized (threshold: {self.similarity_threshold}, "
            f"allowlist categories: {len(self.allowlist)}, "
            f"embedding model: {self.model_name} [lazy-loaded])"
        )
    
    def _ensure_model_loaded(self):
        """Lazy-load the sentence transformer model on first use."""
        if self.model is None:
            import time
            self.logger.info(f"Loading sentence transformer model: {self.model_name}")
            start_time = time.time()
            
            self.model = SentenceTransformer(self.model_name)
            
            load_time = time.time() - start_time
            self.logger.info(f"Model loaded in {load_time:.2f}s")
            
            # Log timeout config if available
            timeout = get_config("matching.embedding_model_timeout", None)
            if timeout:
                self.logger.debug(f"Model load timeout configured: {timeout}s")
    
    def _load_allowlist(self, path: str) -> Dict[str, List[str]]:
        """
        Load allowlist from JSON file.
        
        Returns:
            Dict mapping category names to lists of keywords
        """
        try:
            allowlist_path = Path(path)
            if not allowlist_path.exists():
                self.logger.warning(f"Allowlist not found at {path}, using empty allowlist")
                return {}
            
            with open(allowlist_path, 'r') as f:
                data = json.load(f)
            
            # Extract keywords from allowlist with improved nested structure handling
            allowlist = {}
            for category, items in data.items():
                keywords = []
                
                if isinstance(items, list):
                    # Simple list of keywords
                    keywords = [str(item).lower() for item in items]
                elif isinstance(items, dict):
                    # Handle nested structure: combine values under 'keywords' key or all dict values
                    if "keywords" in items and isinstance(items["keywords"], list):
                        keywords = [str(v).lower() for v in items["keywords"]]
                    else:
                        # Combine all values from nested dict
                        for key, values in items.items():
                            if isinstance(values, list):
                                keywords.extend([str(v).lower() for v in values])
                            elif isinstance(values, str):
                                keywords.append(values.lower())
                
                if keywords:
                    allowlist[category] = keywords
            
            self.logger.info(f"Loaded allowlist with {len(allowlist)} categories")
            return allowlist
        
        except Exception as e:
            self.logger.error(f"Failed to load allowlist: {e}")
            return {}
    
    def canonicalize_title(self, title: str) -> str:
        """
        Normalize market title for better matching.
        
        Args:
            title: Raw market title
            
        Returns:
            Canonicalized title
        """
        # Lowercase
        text = title.lower()
        
        # Remove punctuation except spaces and numbers
        text = re.sub(r'[^\w\s\d]', ' ', text)
        
        # Normalize whitespace
        text = ' '.join(text.split())
        
        return text
    
    def embed_market(self, market: Market, use_cache: bool = True) -> np.ndarray:
        """
        Generate embedding vector for a market.
        
        Args:
            market: Market object
            use_cache: Whether to use cached embeddings
            
        Returns:
            Embedding vector (numpy array)
        """
        # Ensure model is loaded (lazy initialization)
        self._ensure_model_loaded()
        
        # Check cache
        cache_key = f"{market.venue}:{market.id}"
        if use_cache and cache_key in self._embedding_cache:
            return self._embedding_cache[cache_key]
        
        # Combine title and description
        text = self.canonicalize_title(market.title)
        if market.description:
            text += " " + self.canonicalize_title(market.description)
        
        # Generate embedding
        embedding = self.model.encode(text, convert_to_numpy=True)
        
        # Cache
        if use_cache:
            self._embedding_cache[cache_key] = embedding
        
        return embedding
    
    def compute_similarity(self, market_a: Market, market_b: Market) -> float:
        """
        Compute cosine similarity between two markets.
        
        Args:
            market_a: First market
            market_b: Second market
            
        Returns:
            Similarity score (0 to 1)
        """
        # Get embeddings
        emb_a = self.embed_market(market_a)
        emb_b = self.embed_market(market_b)
        
        # Compute cosine similarity
        similarity = np.dot(emb_a, emb_b) / (np.linalg.norm(emb_a) * np.linalg.norm(emb_b))
        
        return float(similarity)
    
    def _check_resolution_compatibility(
        self, market_a: Market, market_b: Market
    ) -> bool:
        """
        Check if two markets have compatible resolution criteria.
        
        Args:
            market_a: First market
            market_b: Second market
            
        Returns:
            True if compatible
        """
        # Check resolution source match
        if self.require_resolution_source_match:
            if market_a.resolution_source and market_b.resolution_source:
                # Normalize resolution sources for comparison
                source_a = market_a.resolution_source.lower()
                source_b = market_b.resolution_source.lower()
                
                # Exact match or overlap in keywords
                if source_a != source_b:
                    # Check for keyword overlap
                    keywords_a = set(source_a.split())
                    keywords_b = set(source_b.split())
                    overlap = keywords_a & keywords_b
                    
                    if not overlap:
                        self.logger.debug(
                            f"Filtered pair due to resolution source mismatch: "
                            f"'{source_a}' vs '{source_b}'"
                        )
                        return False
        
        # Check resolution time compatibility (must overlap or be within reasonable window)
        if market_a.resolution_time and market_b.resolution_time:
            time_diff = abs((market_a.resolution_time - market_b.resolution_time).total_seconds())
            max_days = get_config("matching.max_resolution_time_diff_days", 30)
            max_time_diff = 86400 * max_days
            
            if time_diff > max_time_diff:
                self.logger.debug(
                    f"Filtered pair due to resolution time diff: "
                    f"{market_a.title[:30]}... vs {market_b.title[:30]}... "
                    f"(diff: {time_diff / 86400:.1f} days > {max_days} days)"
                )
                return False
        
        return True
    
    def _is_allowlisted(self, market: Market) -> bool:
        """
        Check if market matches any allowlist category.
        
        Args:
            market: Market to check
            
        Returns:
            True if market matches allowlist
        """
        if not self.allowlist:
            return False
        
        # Canonicalize title for matching
        title_lower = market.title.lower()
        desc_lower = market.description.lower() if market.description else ""
        
        # Check each category
        for category, keywords in self.allowlist.items():
            for keyword in keywords:
                if keyword in title_lower or keyword in desc_lower:
                    return True
        
        return False
    
    def _create_outcome_mapping(self, market_a: Market, market_b: Market) -> OutcomeMapping:
        """
        Create outcome mapping between two binary markets.
        
        For standard binary markets: YES -> YES, NO -> NO
        
        Args:
            market_a: First market
            market_b: Second market
            
        Returns:
            OutcomeMapping object
        """
        # For now, simple direct mapping for binary markets
        # Future: could handle inverted markets or multi-outcome
        
        if not market_a.is_binary or not market_b.is_binary:
            raise ValueError("Only binary markets supported for matching")
        
        return OutcomeMapping(
            market_a_outcomes=market_a.outcomes,
            market_b_outcomes=market_b.outcomes,
            mapping={"YES": "YES", "NO": "NO"}
        )
    
    def match_markets(
        self,
        polymarket_markets: List[Market],
        kalshi_markets: List[Market]
    ) -> List[MatchedPair]:
        """
        Match markets between Polymarket and Kalshi.
        
        Args:
            polymarket_markets: List of Polymarket markets
            kalshi_markets: List of Kalshi markets
            
        Returns:
            List of matched pairs
        """
        self.logger.info(
            f"Matching {len(polymarket_markets)} Polymarket markets with "
            f"{len(kalshi_markets)} Kalshi markets"
        )
        
        # Filter to binary markets only
        pm_binary = [m for m in polymarket_markets if m.is_binary]
        k_binary = [m for m in kalshi_markets if m.is_binary]
        
        self.logger.debug(
            f"Filtered to {len(pm_binary)} Polymarket and {len(k_binary)} Kalshi binary markets"
        )
        
        # Batch compute embeddings for efficiency
        self.logger.debug("Computing embeddings...")
        pm_embeddings = {m.id: self.embed_market(m) for m in pm_binary}
        k_embeddings = {m.id: self.embed_market(m) for m in k_binary}
        
        # Find matches
        matched_pairs = []
        pm_match_counts: Dict[str, int] = {}
        
        for pm_market in pm_binary:
            pm_emb = pm_embeddings[pm_market.id]
            
            # Check if already at max pairs
            if pm_match_counts.get(pm_market.id, 0) >= self.max_pairs_per_market:
                continue
            
            # Compute similarities with all Kalshi markets
            candidates: List[Tuple[Market, float]] = []
            
            for k_market in k_binary:
                k_emb = k_embeddings[k_market.id]
                
                # Compute similarity
                similarity = np.dot(pm_emb, k_emb) / (
                    np.linalg.norm(pm_emb) * np.linalg.norm(k_emb)
                )
                
                # Check threshold
                if similarity >= self.similarity_threshold:
                    candidates.append((k_market, float(similarity)))
            
            # Sort candidates by similarity
            candidates.sort(key=lambda x: x[1], reverse=True)
            
            # Log if no candidates found
            if not candidates:
                # Log top-3 Kalshi markets with similarity below threshold
                all_sims = []
                for k_market in k_binary:
                    k_emb = k_embeddings[k_market.id]
                    sim = float(np.dot(pm_emb, k_emb) / (
                        np.linalg.norm(pm_emb) * np.linalg.norm(k_emb)
                    ))
                    all_sims.append((k_market, sim))
                all_sims.sort(key=lambda x: x[1], reverse=True)
                
                self.logger.debug(
                    f"No candidates above threshold for: {pm_market.title[:40]}..."
                )
                for k_market, sim in all_sims[:3]:
                    self.logger.debug(
                        f"  Top-{all_sims.index((k_market, sim)) + 1}: "
                        f"{k_market.title[:40]}... (sim: {sim:.3f})"
                    )
            
            # Filter and create pairs
            for k_market, similarity in candidates[:self.max_pairs_per_market]:
                # Check resolution compatibility
                if not self._check_resolution_compatibility(pm_market, k_market):
                    self.logger.debug(
                        f"Filtered candidate due to resolution incompatibility: "
                        f"{pm_market.title[:30]}... vs {k_market.title[:30]}..."
                    )
                    continue
                
                # Create outcome mapping
                try:
                    outcome_mapping = self._create_outcome_mapping(pm_market, k_market)
                except ValueError as e:
                    self.logger.warning(f"Failed to create outcome mapping: {e}")
                    continue
                
                # Check if allowlisted
                is_allowlisted = self._is_allowlisted(pm_market) or self._is_allowlisted(k_market)
                
                # Boost score if allowlisted
                adjusted_similarity = similarity
                if is_allowlisted:
                    adjusted_similarity = min(1.0, similarity * 1.1)
                
                # Create matched pair with schema fields
                pair_id = f"{pm_market.id}_{k_market.id}"
                pair = MatchedPair(
                    id=pair_id,
                    market_a_id=pm_market.id,
                    market_b_id=k_market.id,
                    venue_a="polymarket",
                    venue_b="kalshi",
                    title_a=pm_market.title,
                    title_b=k_market.title,
                    similarity_score=adjusted_similarity,
                    resolution_source=pm_market.resolution_source or "Unknown",
                    resolution_time=pm_market.resolution_time,
                    outcome_mapping=outcome_mapping.mapping,  # Use plain dict from OutcomeMapping
                    is_active=True,
                    is_allowlisted=is_allowlisted
                )
                
                # Attach full Market objects as dynamic attributes for downstream code
                pair.market_a = pm_market
                pair.market_b = k_market
                
                matched_pairs.append(pair)
                pm_match_counts[pm_market.id] = pm_match_counts.get(pm_market.id, 0) + 1
                
                self.logger.debug(
                    f"Matched: [{pm_market.title[:40]}...] <-> [{k_market.title[:40]}...] "
                    f"(similarity: {similarity:.3f}, allowlisted: {is_allowlisted})"
                )
        
        self.logger.info(
            f"Created {len(matched_pairs)} matched pairs "
            f"({sum(1 for p in matched_pairs if p.is_allowlisted)} allowlisted)"
        )
        
        # If zero pairs, log actionable hints
        if len(matched_pairs) == 0 and len(pm_binary) > 0 and len(k_binary) > 0:
            self.logger.warning(
                f"Zero matched pairs created from {len(pm_binary)} Polymarket and "
                f"{len(k_binary)} Kalshi markets. Consider:\n"
                f"  - Lowering similarity_threshold (current: {self.similarity_threshold})\n"
                f"  - Increasing max_resolution_time_diff_days "
                f"(current: {get_config('matching.max_resolution_time_diff_days', 30)})\n"
                f"  - Disabling require_resolution_source_match "
                f"(current: {self.require_resolution_source_match})"
            )
        
        return matched_pairs
    
    def refresh_pairs(self, existing_pairs: List[MatchedPair]) -> List[MatchedPair]:
        """
        Re-validate existing pairs and mark inactive if markets closed.
        
        Args:
            existing_pairs: List of existing matched pairs
            
        Returns:
            Updated list of matched pairs
        """
        self.logger.info(f"Refreshing {len(existing_pairs)} matched pairs")
        
        active_pairs = []
        inactive_count = 0
        
        for pair in existing_pairs:
            # Check if both markets still active
            market_a_active = pair.market_a.metadata and pair.market_a.metadata.extra.get("active", True)
            market_b_active = pair.market_b.metadata and pair.market_b.metadata.extra.get("active", True)
            
            if not market_a_active or not market_b_active:
                pair.is_active = False
                inactive_count += 1
            else:
                pair.is_active = True
            
            active_pairs.append(pair)
        
        self.logger.info(
            f"Refreshed pairs: {len(active_pairs) - inactive_count} active, "
            f"{inactive_count} inactive"
        )
        
        return active_pairs
    
    def clear_cache(self):
        """Clear embedding cache."""
        self._embedding_cache.clear()
        self.logger.debug("Cleared embedding cache")

