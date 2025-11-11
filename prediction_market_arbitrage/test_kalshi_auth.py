#!/usr/bin/env python3
"""
Debug script to test Kalshi authentication signature generation
"""

import os
import time
from base64 import b64encode
from dotenv import load_dotenv
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.backends import default_backend

# Load credentials
load_dotenv()
api_key = os.getenv("KALSHI_API_KEY")
api_secret = os.getenv("KALSHI_API_SECRET")

# Load private key
private_key = serialization.load_pem_private_key(
    api_secret.encode(),
    password=None,
    backend=default_backend()
)

# Test signature generation
timestamp = int(time.time() * 1000)
method = "GET"
path = "/trade-api/v2/portfolio/balance"

print("=" * 60)
print("Kalshi Authentication Debug")
print("=" * 60)
print(f"\nAPI Key: {api_key[:20]}...")
print(f"Timestamp: {timestamp}")
print(f"Method: {method}")
print(f"Path: {path}")

# Create message to sign
message = f"{timestamp}{method}{path}"
print(f"\nMessage to sign: {message}")
print(f"Message length: {len(message)} characters")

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
print(f"\nSignature (base64): {signature_b64[:50]}...")
print(f"Signature length: {len(signature_b64)} characters")

print("\n" + "=" * 60)
print("Testing different path formats:")
print("=" * 60)

# Test with just /portfolio/balance
path2 = "/portfolio/balance"
message2 = f"{timestamp}{method}{path2}"
print(f"\n1. Short path: {path2}")
print(f"   Message: {message2}")

# Test with /v2/portfolio/balance
path3 = "/v2/portfolio/balance"
message3 = f"{timestamp}{method}{path3}"
print(f"\n2. /v2 path: {path3}")
print(f"   Message: {message3}")

# Test with full /trade-api/v2/portfolio/balance
path4 = "/trade-api/v2/portfolio/balance"
message4 = f"{timestamp}{method}{path4}"
print(f"\n3. Full path: {path4}")
print(f"   Message: {message4}")

print("\n" + "=" * 60)
print("Key Information:")
print("=" * 60)
print(f"Key type: {type(private_key).__name__}")
print(f"Key size: {private_key.key_size} bits")
print(f"Public numbers (n): {hex(private_key.public_key().public_numbers().n)[:50]}...")

print("\n" + "=" * 60)
print("Done!")
print("=" * 60)

