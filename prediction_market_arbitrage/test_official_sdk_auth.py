#!/usr/bin/env python3
"""
Test with the official Kalshi SDK to see if auth works
"""

import os
from dotenv import load_dotenv
from kalshi_python import KalshiClient, Configuration

load_dotenv()

api_key = os.getenv("KALSHI_API_KEY")
api_secret = os.getenv("KALSHI_API_SECRET")
demo_mode = os.getenv("KALSHI_DEMO_MODE", "true").lower() == "true"

print("="*60)
print("Testing with Official Kalshi Python SDK")
print("="*60)
print(f"API Key: {api_key[:20]}...")
print(f"Demo Mode: {demo_mode}")
print()

try:
    # Create configuration
    config = Configuration(
        host='https://demo-api.kalshi.co' if demo_mode else 'https://api.kalshi.com'
    )
    
    print(f"Connecting to: {config.host}")
    
    # Create client with key_id and private_key
    client = KalshiClient(
        key_id=api_key,
        private_key=api_secret,
        configuration=config
    )
    
    print("\nAttempting to get balance...")
    balance = client.get_balance()
    
    print("✅ SUCCESS!")
    print(f"Balance: {balance}")
    
except Exception as e:
    print(f"❌ FAILED: {e}")
    print(f"Error type: {type(e).__name__}")
    
    # Check if it's an auth error
    if "401" in str(e) or "Unauthorized" in str(e) or "authentication" in str(e).lower():
        print("\n" + "="*60)
        print("DIAGNOSIS: Authentication Error")
        print("="*60)
        print()
        print("The API key is NOT RECOGNIZED by Kalshi.")
        print()
        print("Possible causes:")
        print("  1. API key and private key don't match")
        print("     - They must be generated together as a pair")
        print("     - If you regenerated one, you need to regenerate both")
        print()
        print("  2. API key was deleted or deactivated")
        print()
        print("  3. Wrong environment (demo vs production)")
        print()
        print("How to fix:")
        print("  1. Go to Kalshi website and log in")
        print("  2. Navigate to Settings -> API")
        print("  3. Generate a NEW API key pair")
        print("  4. Update your .env file with BOTH:")
        print("     - KALSHI_API_KEY (the UUID)")
        print("     - KALSHI_API_SECRET (the full RSA private key)")
        print("  5. Make sure you're using the correct environment")
        print("     - Set KALSHI_DEMO_MODE=true for demo")
        print("     - Set KALSHI_DEMO_MODE=false for production")
        print()
    
print("\n" + "="*60)
print("Done")
print("="*60)

