#!/usr/bin/env python3
"""
Test Kalshi API request with debug output
"""

import asyncio
import os
import time
from base64 import b64encode
from urllib.parse import urlparse
from dotenv import load_dotenv
import aiohttp
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.backends import default_backend

# Load credentials
load_dotenv()
api_key = os.getenv("KALSHI_API_KEY")
api_secret = os.getenv("KALSHI_API_SECRET")
demo_mode = os.getenv("KALSHI_DEMO_MODE", "true").lower() == "true"

# Load private key
private_key = serialization.load_pem_private_key(
    api_secret.encode(),
    password=None,
    backend=default_backend()
)

base_url = "https://demo-api.kalshi.co/trade-api/v2" if demo_mode else "https://api.elections.kalshi.com/trade-api/v2"

async def test_request():
    # Test different path formats
    tests = [
        ("Full path", "/trade-api/v2/portfolio/balance"),
        ("Short path", "/portfolio/balance"),
        ("V2 path", "/v2/portfolio/balance"),
    ]
    
    async with aiohttp.ClientSession() as session:
        for test_name, sign_path in tests:
            print("\n" + "=" * 60)
            print(f"Testing: {test_name}")
            print("=" * 60)
            
            timestamp = int(time.time() * 1000)
            method = "GET"
            
            # Always request to /portfolio/balance endpoint
            request_path = "/portfolio/balance"
            url = base_url + request_path
            
            # Create message to sign
            message = f"{timestamp}{method}{sign_path}"
            
            print(f"URL: {url}")
            print(f"Sign path: {sign_path}")
            print(f"Message: {message}")
            
            # Generate signature
            signature = private_key.sign(
                message.encode(),
                padding.PSS(
                    mgf=padding.MGF1(hashes.SHA256()),
                    salt_length=padding.PSS.MAX_LENGTH
                ),
                hashes.SHA256()
            )
            
            signature_b64 = b64encode(signature).decode()
            
            headers = {
                "KALSHI-ACCESS-KEY": api_key,
                "KALSHI-ACCESS-TIMESTAMP": str(timestamp),
                "KALSHI-ACCESS-SIGNATURE": signature_b64,
                "Content-Type": "application/json"
            }
            
            print(f"Timestamp: {timestamp}")
            print(f"Signature: {signature_b64[:50]}...")
            
            try:
                async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=10)) as response:
                    status = response.status
                    text = await response.text()
                    
                    print(f"\nResponse Status: {status}")
                    if status == 200:
                        print("✅ SUCCESS!")
                        print(f"Response: {text[:200]}")
                        return  # Exit on first success
                    else:
                        print(f"❌ FAILED")
                        print(f"Response: {text[:500]}")
            except Exception as e:
                print(f"❌ Exception: {e}")
    
    print("\n" + "=" * 60)
    print("All tests completed")
    print("=" * 60)

if __name__ == "__main__":
    asyncio.run(test_request())

