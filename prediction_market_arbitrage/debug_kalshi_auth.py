#!/usr/bin/env python3
"""
Debug Kalshi Authentication - Test different signature formats
"""

import os
import time
from dotenv import load_dotenv
from cryptography.hazmat.primitives import serialization, hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.backends import default_backend
from base64 import b64encode
import requests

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

print(f"Testing authentication with:")
print(f"  Base URL: {base_url}")
print(f"  API Key: {api_key[:20]}...")
print(f"  Demo Mode: {demo_mode}")
print()

def test_signature_format(path_for_signature, endpoint_path, description):
    """Test a specific signature path format"""
    print(f"\n{'='*60}")
    print(f"Test: {description}")
    print(f"{'='*60}")
    print(f"  Signature path: {path_for_signature}")
    print(f"  Request URL: {base_url}{endpoint_path}")
    
    timestamp = int(time.time() * 1000)
    method = "GET"
    
    # Create message for signature
    message = f"{timestamp}{method}{path_for_signature}"
    print(f"  Signature message: {message[:80]}...")
    
    # Sign
    signature = private_key.sign(
        message.encode(),
        padding.PSS(
            mgf=padding.MGF1(hashes.SHA256()),
            salt_length=padding.PSS.MAX_LENGTH
        ),
        hashes.SHA256()
    )
    signature_b64 = b64encode(signature).decode()
    
    # Make request
    headers = {
        "KALSHI-ACCESS-KEY": api_key,
        "KALSHI-ACCESS-TIMESTAMP": str(timestamp),
        "KALSHI-ACCESS-SIGNATURE": signature_b64,
        "Content-Type": "application/json"
    }
    
    url = base_url + endpoint_path
    
    try:
        response = requests.get(url, headers=headers, timeout=10)
        print(f"  ✅ Status: {response.status_code}")
        if response.status_code == 200:
            print(f"  ✅✅ SUCCESS! This is the correct format!")
            print(f"  Response: {response.json()}")
            return True
        else:
            print(f"  ❌ Failed: {response.text[:200]}")
            return False
    except Exception as e:
        print(f"  ❌ Exception: {e}")
        return False

# Test different signature formats
print("\n" + "="*60)
print("TESTING DIFFERENT SIGNATURE PATH FORMATS")
print("="*60)

endpoint = "/portfolio/balance"

# Format 1: Full path with /trade-api/v2 prefix
test_signature_format(
    "/trade-api/v2" + endpoint,
    endpoint,
    "Format 1: Full path with /trade-api/v2 prefix"
)

# Format 2: Just the endpoint path
test_signature_format(
    endpoint,
    endpoint,
    "Format 2: Just the endpoint path without prefix"
)

# Format 3: Try /v2/
test_signature_format(
    "/v2" + endpoint,
    endpoint,
    "Format 3: Just /v2/ prefix"
)

print("\n" + "="*60)
print("DONE - Check which format succeeded above")
print("="*60)
