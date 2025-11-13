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
from difflib import SequenceMatcher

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
        
        # Contradiction detection patterns
        self.contradiction_patterns = self._init_contradiction_patterns()

        # Inverted market patterns
        self.inverted_patterns = [
            r'\bnot\b', r'\bwon\'?t\b', r'\bwill not\b', r'\bfail to\b',
            r'\blose\b', r'\blosing\b', r'\bdefeat\b', r'\bbelow\b',
            r'\bunder\b', r'\bless than\b', r'\bmiss\b'
        ]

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
    
    def _init_contradiction_patterns(self) -> List[Tuple[Set[str], Set[str]]]:
        """
        Initialize patterns for detecting contradictory markets.

        Returns:
            List of tuples containing opposing keyword sets
        """
        return [
            # Winner/loser patterns
            ({'win', 'wins', 'winner', 'victory'}, {'lose', 'loses', 'loser', 'defeat'}),
            # Positive/negative outcomes
            ({'beat', 'exceed', 'above', 'over', 'higher'}, {'miss', 'below', 'under', 'lower'}),
            # Direction patterns
            ({'increase', 'rise', 'growth', 'up'}, {'decrease', 'fall', 'decline', 'down'}),
            # Candidate-specific (elections)
            ({'trump', 'republican'}, {'harris', 'biden', 'democrat'}),
            # Yes/no explicit
            ({'yes', 'will'}, {'no', 'not', 'won\'t', 'will not'}),
        ]

    def _fuzzy_match(self, str1: str, str2: str, threshold: float = 0.6) -> bool:
        """
        Check if two strings match using fuzzy string matching.

        Args:
            str1: First string
            str2: Second string
            threshold: Similarity threshold (0 to 1)

        Returns:
            True if strings are similar enough
        """
        if not str1 or not str2:
            return False

        # Normalize
        s1 = str1.lower().strip()
        s2 = str2.lower().strip()

        # Exact match
        if s1 == s2:
            return True

        # Check if one contains the other
        if s1 in s2 or s2 in s1:
            return True

        # Fuzzy similarity
        similarity = SequenceMatcher(None, s1, s2).ratio()
        return similarity >= threshold

    def _detect_contradiction(self, market_a: Market, market_b: Market) -> bool:
        """
        Detect if two markets have contradictory outcomes.

        Args:
            market_a: First market
            market_b: Second market

        Returns:
            True if markets appear to contradict each other
        """
        # Canonicalize titles
        title_a = self.canonicalize_title(market_a.title)
        title_b = self.canonicalize_title(market_b.title)

        # Extract words
        words_a = set(title_a.split())
        words_b = set(title_b.split())

        # Check each contradiction pattern
        for positive_set, negative_set in self.contradiction_patterns:
            has_positive_a = bool(words_a & positive_set)
            has_negative_a = bool(words_a & negative_set)
            has_positive_b = bool(words_b & positive_set)
            has_negative_b = bool(words_b & negative_set)

            # If one market has positive and other has negative from same pattern
            if (has_positive_a and has_negative_b) or (has_negative_a and has_positive_b):
                # Check if rest of the titles are similar (same event, different outcome)
                # Remove pattern words and compare
                filtered_a = words_a - positive_set - negative_set
                filtered_b = words_b - positive_set - negative_set

                # If significant overlap in remaining words, likely contradiction
                overlap = filtered_a & filtered_b
                if len(overlap) >= 2:  # At least 2 common words
                    self.logger.debug(
                        f"Detected contradiction: '{market_a.title[:40]}...' vs "
                        f"'{market_b.title[:40]}...' (pattern: {positive_set} vs {negative_set})"
                    )
                    return True

        return False

    def _detect_inverted_market(self, market: Market) -> bool:
        """
        Detect if a market represents an inverted/negative outcome.

        Args:
            market: Market to check

        Returns:
            True if market appears to be inverted (e.g., "Will NOT happen")
        """
        title_lower = market.title.lower()

        for pattern in self.inverted_patterns:
            if re.search(pattern, title_lower):
                return True

        return False

    def _compute_match_confidence(
        self,
        market_a: Market,
        market_b: Market,
        similarity: float,
        is_allowlisted: bool
    ) -> float:
        """
        Compute overall match confidence score based on multiple factors.

        Args:
            market_a: First market
            market_b: Second market
            similarity: Embedding similarity score
            is_allowlisted: Whether pair is in allowlist

        Returns:
            Confidence score (0 to 1)
        """
        confidence = similarity

        # Boost for allowlist
        if is_allowlisted:
            confidence = min(1.0, confidence * 1.1)

        # Boost for similar resolution times
        if market_a.resolution_time and market_b.resolution_time:
            time_diff_days = abs((market_a.resolution_time - market_b.resolution_time).total_seconds()) / 86400
            if time_diff_days < 1:
                confidence = min(1.0, confidence * 1.05)
            elif time_diff_days > 7:
                confidence = confidence * 0.95

        # Boost for matching resolution sources
        if market_a.resolution_source and market_b.resolution_source:
            if self._fuzzy_match(market_a.resolution_source, market_b.resolution_source, threshold=0.7):
                confidence = min(1.0, confidence * 1.08)

        # Penalize inverted markets (requires special handling)
        inverted_a = self._detect_inverted_market(market_a)
        inverted_b = self._detect_inverted_market(market_b)
        if inverted_a != inverted_b:  # One inverted, one not
            confidence = confidence * 0.85
            self.logger.debug(
                f"Inverted market detected: {market_a.title[:40] if inverted_a else market_b.title[:40]}..."
            )

        return float(confidence)

    def _explain_match(
        self,
        market_a: Market,
        market_b: Market,
        similarity: float,
        is_allowlisted: bool
    ) -> Dict[str, any]:
        """
        Generate explanation for why two markets were matched.

        Args:
            market_a: First market
            market_b: Second market
            similarity: Similarity score
            is_allowlisted: Whether pair is allowlisted

        Returns:
            Dictionary with explanation details
        """
        explanation = {
            'similarity_score': similarity,
            'is_allowlisted': is_allowlisted,
            'matching_keywords': [],
            'resolution_source_match': False,
            'resolution_time_diff_days': None,
            'inverted_markets': []
        }

        # Find matching keywords
        words_a = set(self.canonicalize_title(market_a.title).split())
        words_b = set(self.canonicalize_title(market_b.title).split())
        matching_keywords = words_a & words_b
        # Filter out common words
        stopwords = {'will', 'the', 'a', 'an', 'of', 'in', 'on', 'at', 'to', 'for', 'by', 'with', 'and', 'or', 'be'}
        explanation['matching_keywords'] = list(matching_keywords - stopwords)

        # Resolution source
        if market_a.resolution_source and market_b.resolution_source:
            explanation['resolution_source_match'] = self._fuzzy_match(
                market_a.resolution_source,
                market_b.resolution_source,
                threshold=0.7
            )

        # Resolution time
        if market_a.resolution_time and market_b.resolution_time:
            diff = abs((market_a.resolution_time - market_b.resolution_time).total_seconds()) / 86400
            explanation['resolution_time_diff_days'] = round(diff, 1)

        # Inverted markets
        if self._detect_inverted_market(market_a):
            explanation['inverted_markets'].append('market_a')
        if self._detect_inverted_market(market_b):
            explanation['inverted_markets'].append('market_b')

        return explanation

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
        # Check resolution source match with improved fuzzy matching
        if self.require_resolution_source_match:
            if market_a.resolution_source and market_b.resolution_source:
                # Use fuzzy matching for resolution sources
                if not self._fuzzy_match(
                    market_a.resolution_source,
                    market_b.resolution_source,
                    threshold=0.6
                ):
                    self.logger.debug(
                        f"Filtered pair due to resolution source mismatch: "
                        f"'{market_a.resolution_source}' vs '{market_b.resolution_source}'"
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
        Check if market matches any allowlist category using fuzzy matching.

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
        combined_text = f"{title_lower} {desc_lower}"

        # Check each category
        for category, keywords in self.allowlist.items():
            for keyword in keywords:
                # Exact substring match (fast path)
                if keyword in title_lower or keyword in desc_lower:
                    return True

                # Fuzzy match for multi-word keywords
                if ' ' in keyword:
                    # For phrases, use fuzzy matching
                    if self._fuzzy_match(keyword, combined_text, threshold=0.75):
                        self.logger.debug(
                            f"Fuzzy allowlist match: '{keyword}' in '{market.title[:40]}...'"
                        )
                        return True

        return False
    
    def _create_outcome_mapping(self, market_a: Market, market_b: Market) -> OutcomeMapping:
        """
        Create outcome mapping between two binary markets.

        Handles both standard and inverted markets:
        - Standard: YES -> YES, NO -> NO
        - Inverted (one market has NOT): YES -> NO, NO -> YES

        Args:
            market_a: First market
            market_b: Second market

        Returns:
            OutcomeMapping object
        """
        if not market_a.is_binary or not market_b.is_binary:
            raise ValueError("Only binary markets supported for matching")

        # Detect if markets are inverted
        inverted_a = self._detect_inverted_market(market_a)
        inverted_b = self._detect_inverted_market(market_b)

        # If one is inverted and the other isn't, flip the mapping
        if inverted_a != inverted_b:
            self.logger.info(
                f"Creating inverted outcome mapping: "
                f"'{market_a.title[:40]}...' vs '{market_b.title[:40]}...'"
            )
            mapping = {"YES": "NO", "NO": "YES"}
        else:
            # Standard mapping
            mapping = {"YES": "YES", "NO": "NO"}

        return OutcomeMapping(
            market_a_outcomes=market_a.outcomes,
            market_b_outcomes=market_b.outcomes,
            mapping=mapping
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
                # Check for contradictions (CRITICAL: prevents matching opposing outcomes)
                if self._detect_contradiction(pm_market, k_market):
                    self.logger.warning(
                        f"Filtered contradictory pair: "
                        f"'{pm_market.title[:40]}...' vs '{k_market.title[:40]}...'"
                    )
                    continue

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

                # Compute confidence score (replaces simple similarity boost)
                confidence_score = self._compute_match_confidence(
                    pm_market, k_market, similarity, is_allowlisted
                )

                # Generate match explanation
                explanation = self._explain_match(
                    pm_market, k_market, similarity, is_allowlisted
                )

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
                    similarity_score=confidence_score,  # Use confidence instead of raw similarity
                    resolution_source=pm_market.resolution_source or "Unknown",
                    resolution_time=pm_market.resolution_time,
                    outcome_mapping=outcome_mapping.mapping,
                    is_active=True,
                    is_allowlisted=is_allowlisted,
                    metadata={
                        'raw_similarity': float(similarity),
                        'confidence_score': float(confidence_score),
                        'explanation': explanation
                    }
                )

                # Attach full Market objects as dynamic attributes for downstream code
                pair.market_a = pm_market
                pair.market_b = k_market

                matched_pairs.append(pair)
                pm_match_counts[pm_market.id] = pm_match_counts.get(pm_market.id, 0) + 1

                # Enhanced logging with explanation
                self.logger.debug(
                    f"Matched: [{pm_market.title[:40]}...] <-> [{k_market.title[:40]}...] "
                    f"(raw_sim: {similarity:.3f}, confidence: {confidence_score:.3f}, "
                    f"allowlisted: {is_allowlisted}, keywords: {explanation['matching_keywords'][:3]})"
                )
        
        # Calculate statistics
        allowlisted_count = sum(1 for p in matched_pairs if p.is_allowlisted)
        inverted_count = sum(
            1 for p in matched_pairs
            if p.metadata.get('explanation', {}).get('inverted_markets', [])
        )
        avg_confidence = (
            sum(p.similarity_score for p in matched_pairs) / len(matched_pairs)
            if matched_pairs else 0
        )

        self.logger.info(
            f"Created {len(matched_pairs)} matched pairs: "
            f"{allowlisted_count} allowlisted, "
            f"{inverted_count} with inverted markets, "
            f"avg confidence: {avg_confidence:.3f}"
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

