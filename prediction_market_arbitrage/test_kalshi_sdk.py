#!/usr/bin/env python3
"""
Test Kalshi API using the official SDK
"""

import os
from dotenv import load_dotenv
from kalshi_python.api_client import ApiClient, Configuration
from kalshi_python.api import portfolio_api

# Load credentials
load_dotenv()
api_key = os.getenv("KALSHI_API_KEY")
api_secret = os.getenv("KALSHI_API_SECRET")
demo_mode = os.getenv("KALSHI_DEMO_MODE", "true").lower() == "true"

print("=" * 60)
print("Testing Kalshi API with Official SDK")
print("=" * 60)
print(f"\nAPI Key: {api_key[:20]}...")
print(f"Mode: {'DEMO' if demo_mode else 'PRODUCTION'}")

# Configure API client
config = Configuration()
if demo_mode:
    config.host = "https://demo-api.kalshi.co/trade-api/v2"
else:
    config.host = "https://api.elections.kalshi.com/trade-api/v2"

# Set API key authentication
config.api_key['KALSHI-ACCESS-KEY'] = api_key
config.api_key_prefix['KALSHI-ACCESS-KEY'] = ''

print(f"Host: {config.host}")

# Create API client
with ApiClient(config) as api_client:
    # Create portfolio API instance
    api_instance = portfolio_api.PortfolioApi(api_client)
    
    try:
        print("\nFetching portfolio balance...")
        api_response = api_instance.get_balance()
        print("✅ SUCCESS!")
        print(f"Balance: {api_response}")
    except Exception as e:
        print(f"❌ FAILED: {e}")
        print(f"Error type: {type(e).__name__}")

print("\n" + "=" * 60)
print("Done!")
print("=" * 60)

