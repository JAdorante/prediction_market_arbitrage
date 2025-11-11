from __future__ import annotations

import os
from typing import Any, Dict, Optional, TypedDict

import yaml
from dotenv import load_dotenv


class ConfigurationError(Exception):
    pass


class ThresholdsConfig(TypedDict):
    edge_floor: float
    slippage_buffer: float
    take_profit_threshold: float
    convergence_epsilon: float


class RateLimitingConfig(TypedDict):
    api_request_delay: float
    market_poll_interval: int
    cool_down_per_market: int


class MatchingConfig(TypedDict):
    similarity_threshold: float
    embedding_model: str
    allowlist_path: str


class ExecutionConfig(TypedDict):
    max_position_size: int
    atomic_execution_timeout: int


class StorageConfig(TypedDict):
    database_path: str
    log_directory: str


class FeesConfig(TypedDict):
    kalshi_fee_table_path: str
    polymarket_gas_estimate: float


class AppConfig(TypedDict):
    thresholds: ThresholdsConfig
    rate_limiting: RateLimitingConfig
    matching: MatchingConfig
    execution: ExecutionConfig
    storage: StorageConfig
    fees: FeesConfig
    env: Dict[str, Any]


_CONFIG_CACHE: Optional[AppConfig] = None


def _deep_merge(base: Dict[str, Any], updates: Dict[str, Any]) -> Dict[str, Any]:
    result = dict(base)
    for k, v in updates.items():
        if isinstance(v, dict) and isinstance(result.get(k), dict):
            result[k] = _deep_merge(result[k], v)
        else:
            result[k] = v
    return result


def _apply_env_overrides(config: Dict[str, Any]) -> Dict[str, Any]:
    # Environment variables prefixed with ARB_ override YAML values
    # Example: ARB_THRESHOLDS_EDGE_FLOOR=1.0 -> config["thresholds"]["edge_floor"]
    for key, value in os.environ.items():
        if not key.startswith("ARB_"):
            continue
        path = key[4:].lower().split("_")
        ref = config
        for part in path[:-1]:
            if part not in ref or not isinstance(ref[part], dict):
                ref[part] = {}
            ref = ref[part]
        # Basic type inference: try to cast to int/float/bool
        casted: Any = value
        if value.lower() in {"true", "false"}:
            casted = value.lower() == "true"
        else:
            try:
                if "." in value:
                    casted = float(value)
                else:
                    casted = int(value)
            except ValueError:
                casted = value
        ref[path[-1]] = casted
    return config


def load_config(config_path: str = None) -> AppConfig:
    global _CONFIG_CACHE
    if _CONFIG_CACHE is not None:
        return _CONFIG_CACHE

    load_dotenv()

    # Priority: passed parameter > env variable > default
    if config_path is None:
        config_path = os.getenv("ARB_CONFIG_PATH", "config.yaml")
    if not os.path.exists(config_path):
        raise ConfigurationError(f"config file not found at {config_path}")

    with open(config_path, "r", encoding="utf-8") as f:
        yaml_config = yaml.safe_load(f) or {}

    # Minimal structure
    yaml_config = {
        **yaml_config,
        "env": {
            "POLYMARKET_API_KEY": os.getenv("POLYMARKET_API_KEY"),
            "POLYMARKET_PRIVATE_KEY": os.getenv("POLYMARKET_PRIVATE_KEY"),
            "POLYMARKET_SECRET": os.getenv("POLYMARKET_SECRET"),
            "POLYMARKET_PASSPHRASE": os.getenv("POLYMARKET_PASSPHRASE"),
            "KALSHI_API_KEY": os.getenv("KALSHI_API_KEY"),
            "KALSHI_API_SECRET": os.getenv("KALSHI_API_SECRET"),
            "KALSHI_DEMO_MODE": os.getenv("KALSHI_DEMO_MODE", "true").lower() == "true",
            "LOG_LEVEL": os.getenv("LOG_LEVEL", "INFO"),
        },
    }

    yaml_config = _apply_env_overrides(yaml_config)

    # Validate required env keys
    # At least one platform must be configured
    has_kalshi = yaml_config["env"].get("KALSHI_API_KEY") and yaml_config["env"].get("KALSHI_API_SECRET")
    has_polymarket = yaml_config["env"].get("POLYMARKET_API_KEY") and yaml_config["env"].get("POLYMARKET_SECRET")
    
    if not has_kalshi and not has_polymarket:
        raise ConfigurationError(
            "At least one platform must be configured. "
            "Missing credentials for both Kalshi (KALSHI_API_KEY, KALSHI_API_SECRET) "
            "and Polymarket (POLYMARKET_API_KEY, POLYMARKET_SECRET)"
        )

    # Validate required sections
    required_sections = [
        "thresholds",
        "rate_limiting",
        "matching",
        "execution",
        "storage",
        "fees",
    ]
    missing_sections = [s for s in required_sections if s not in yaml_config]
    if missing_sections:
        raise ConfigurationError(f"Missing required config sections: {', '.join(missing_sections)}")

    _CONFIG_CACHE = yaml_config  # type: ignore[assignment]
    return _CONFIG_CACHE  # type: ignore[return-value]


def get_config(key_path: str, default: Any = None) -> Any:
    cfg = load_config()
    parts = key_path.split(".") if key_path else []
    ref: Any = cfg
    for p in parts:
        if not isinstance(ref, dict) or p not in ref:
            return default
        ref = ref[p]
    return ref


