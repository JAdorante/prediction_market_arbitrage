#!/usr/bin/env python3
"""
Kalshi Setup and Testing Script

This script helps you:
1. Verify your Kalshi API credentials
2. Check your account balance
3. Test API connectivity and authentication
4. View your portfolio and open orders
5. Test market data fetching

Usage:
    python setup_kalshi.py
"""

import os
import sys
import asyncio
from dotenv import load_dotenv

try:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.backends import default_backend
except ImportError:
    print("ERROR: cryptography not installed")
    print("Please run: pip install cryptography")
    sys.exit(1)

try:
    import aiohttp
except ImportError:
    print("ERROR: aiohttp not installed")
    print("Please run: pip install aiohttp")
    sys.exit(1)


def load_credentials():
    """Load credentials from environment."""
    load_dotenv()
    
    api_key = os.getenv("KALSHI_API_KEY")
    api_secret = os.getenv("KALSHI_API_SECRET")
    demo_mode = os.getenv("KALSHI_DEMO_MODE", "true").lower() == "true"
    
    return api_key, api_secret, demo_mode


def print_section(title):
    """Print a formatted section header."""
    print("\n" + "=" * 60)
    print(f"  {title}")
    print("=" * 60)


def validate_private_key(api_secret):
    """
    Validate that the API secret is a valid RSA private key.
    
    Returns:
        Tuple of (is_valid, private_key_object, error_message)
    """
    if not api_secret:
        return False, None, "API secret is empty"
    
    try:
        # Try to load as PEM-encoded key
        private_key = serialization.load_pem_private_key(
            api_secret.encode(),
            password=None,
            backend=default_backend()
        )
        return True, private_key, None
    except ValueError as e:
        return False, None, f"Invalid PEM format: {e}"
    except Exception as e:
        return False, None, f"Failed to load key: {e}"


async def test_kalshi_connection(api_key, api_secret, demo_mode):
    """
    Test connection and authentication with Kalshi API.
    
    Returns:
        Tuple of (success, client_object)
    """
    # Import the Kalshi client from the services module
    try:
        from services.ingest_kalshi import KalshiRESTClient
    except ImportError:
        print("⚠️  Could not import KalshiRESTClient from services")
        print("Creating a simple test client...")
        
        # Create a minimal test client inline
        from base64 import b64encode
        import time
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding
        
        class SimpleKalshiClient:
            def __init__(self, api_key, api_secret, demo_mode):
                self.api_key = api_key
                self.base_url = "https://demo-api.kalshi.co/trade-api/v2" if demo_mode else "https://api.elections.kalshi.com/trade-api/v2"
                self.private_key = serialization.load_pem_private_key(
                    api_secret.encode(),
                    password=None,
                    backend=default_backend()
                )
                self.session = None
            
            def _generate_signature(self, timestamp, method, path):
                message = f"{timestamp}{method.upper()}{path}"
                signature = self.private_key.sign(
                    message.encode(),
                    padding.PSS(
                        mgf=padding.MGF1(hashes.SHA256()),
                        salt_length=padding.PSS.MAX_LENGTH
                    ),
                    hashes.SHA256()
                )
                return b64encode(signature).decode()
            
            def _get_auth_headers(self, method, path):
                timestamp = int(time.time() * 1000)
                signature = self._generate_signature(timestamp, method, path)
                return {
                    "KALSHI-ACCESS-KEY": self.api_key,
                    "KALSHI-ACCESS-TIMESTAMP": str(timestamp),
                    "KALSHI-ACCESS-SIGNATURE": signature,
                    "Content-Type": "application/json"
                }
            
            async def _request(self, method, path, params=None, json_data=None):
                if not self.session:
                    self.session = aiohttp.ClientSession()
                
                # For signature, we need the full path including /trade-api/v2
                from urllib.parse import urlparse
                parsed_base = urlparse(self.base_url)
                full_path = parsed_base.path + path
                
                url = self.base_url + path
                headers = self._get_auth_headers(method, full_path)
                
                async with self.session.request(
                    method,
                    url,
                    headers=headers,
                    params=params,
                    json=json_data,
                    timeout=aiohttp.ClientTimeout(total=10)
                ) as response:
                    if response.status == 200:
                        return await response.json()
                    elif response.status in (401, 403):
                        raise ValueError(f"Authentication failed: {response.status}")
                    else:
                        error_text = await response.text()
                        raise Exception(f"Request failed: {error_text}")
            
            async def close(self):
                if self.session:
                    await self.session.close()
        
        try:
            client = SimpleKalshiClient(api_key, api_secret, demo_mode)
            return True, client
        except Exception as e:
            return False, None
    else:
        try:
            client = KalshiRESTClient(api_key, api_secret, demo_mode)
            return True, client
        except Exception as e:
            print(f"❌ Failed to initialize client: {e}")
            return False, None


async def main():
    """Main setup function."""
    print_section("Kalshi API Setup")
    
    # Load credentials
    api_key, api_secret, demo_mode = load_credentials()
    
    # Check if credentials are set
    if not api_key or api_key == "your_kalshi_api_key_here":
        print("\n❌ ERROR: KALSHI_API_KEY not set in .env file")
        print("\nSteps to fix:")
        print("1. Make sure .env file exists (copy from env_template.txt if needed)")
        print("2. Add your Kalshi API Key (UUID format)")
        print("3. Add your Kalshi RSA Private Key")
        print("4. Run this script again")
        print("\nHow to get your API credentials:")
        print("- Go to Kalshi website and log in")
        print("- Navigate to API settings")
        print("- Generate a new API key pair (API Key ID + RSA Private Key)")
        print("\n⚠️  WARNING: Keep your private key secure!")
        return False
    
    if not api_secret or api_secret == "your_kalshi_private_key_pem_format":
        print("\n❌ ERROR: KALSHI_API_SECRET not set in .env file")
        print("\nThe API secret should be your RSA private key in PEM format")
        print("It should start with: -----BEGIN RSA PRIVATE KEY-----")
        return False
    
    print(f"\n✓ Found API key in environment")
    print(f"✓ API Key: {api_key[:20]}...")
    print(f"✓ Mode: {'DEMO' if demo_mode else 'LIVE TRADING'}")
    
    # Validate private key
    print_section("Validating RSA Private Key")
    
    is_valid, private_key, error_msg = validate_private_key(api_secret)
    
    if not is_valid:
        print(f"\n❌ ERROR: Invalid private key")
        print(f"Error: {error_msg}")
        print("\nThe private key should be in PEM format:")
        print("-----BEGIN RSA PRIVATE KEY-----")
        print("MIIEo...")
        print("...")
        print("-----END RSA PRIVATE KEY-----")
        print("\nMake sure it's properly formatted in your .env file")
        print("For multi-line keys, use escaped newlines (\\n) or quotes")
        return False
    
    print("✓ Private key loaded successfully")
    print(f"✓ Key type: {type(private_key).__name__}")
    print(f"✓ Key size: {private_key.key_size} bits")
    
    # Initialize client
    print_section("Initializing Kalshi Client")
    
    success, client = await test_kalshi_connection(api_key, api_secret, demo_mode)
    
    if not success or not client:
        print("❌ Failed to initialize Kalshi client")
        return False
    
    print("✓ Client initialized successfully")
    print(f"✓ Base URL: {client.base_url if hasattr(client, 'base_url') else 'N/A'}")
    
    # Test authentication
    print_section("Testing API Authentication")
    
    try:
        # Try to get balance (requires authentication)
        response = await client._request("GET", "/portfolio/balance")
        print("✓ Authentication successful!")
        # The balance field is directly an integer, not a nested dict
        balance_cents = response.get("balance", 0)
        balance_dollars = balance_cents / 100.0
        print(f"✓ Account Balance: ${balance_dollars:,.2f}")
    except ValueError as e:
        # Auth error (401/403)
        print("❌ Authentication failed")
        print("Please check your API key and private key")
        print(f"Error: {e}")
        await client.close()
        return False
    except Exception as e:
        print(f"❌ Authentication test failed: {e}")
        import traceback
        print(f"Details: {traceback.format_exc()}")
        await client.close()
        return False
    
    # Check portfolio
    print_section("Portfolio Information")
    
    try:
        response = await client._request("GET", "/portfolio/positions")
        positions = response.get("positions", [])
        if positions and len(positions) > 0:
            print(f"\n✓ Found {len(positions)} open position(s)")
            for pos in positions[:5]:  # Show first 5
                ticker = pos.get("ticker", "N/A")
                position = pos.get("position", 0)
                pnl = pos.get("realized_pnl", 0) / 100.0
                print(f"  {ticker}: {position} contracts (P&L: ${pnl:+.2f})")
        else:
            print("✓ No open positions")
    except Exception as e:
        print(f"⚠️  Could not retrieve positions: {e}")
    
    # Check open orders
    print_section("Open Orders")
    
    try:
        response = await client._request("GET", "/portfolio/orders", params={"status": "resting"})
        orders = response.get("orders", [])
        if orders and len(orders) > 0:
            print(f"\n✓ Found {len(orders)} open order(s)")
            for order in orders[:5]:  # Show first 5
                order_id = order.get("order_id", "N/A")
                ticker = order.get("ticker", "N/A")
                side = order.get("side", "N/A")
                count = order.get("remaining_count", 0)
                price = order.get("yes_price", 0) / 100.0
                print(f"  Order {order_id[:8]}...: {side.upper()} {count} @ ${price:.2f} on {ticker}")
        else:
            print("✓ No open orders")
    except Exception as e:
        print(f"⚠️  Could not retrieve orders: {e}")
    
    # Test market data
    print_section("Market Data Test")
    
    try:
        print("\nFetching markets...")
        # Demo API may have limited or no market data available
        try:
            response = await client._request("GET", "/markets", params={"status": "open"})
        except Exception as e1:
            # Try without parameters if status filter fails
            print(f"  (Note: Status filter not supported, trying without filters)")
            try:
                response = await client._request("GET", "/markets")
            except Exception as e2:
                raise Exception(f"Markets endpoint not accessible: {e2}")
        
        markets = response.get("markets", [])
        if markets and len(markets) > 0:
            print(f"\n✓ Found {len(markets)} market(s) (showing first 5)")
            for market in markets[:5]:
                title = market.get("title", "N/A")
                ticker = market.get("ticker", "N/A")
                volume = market.get("volume", 0)
                yes_bid = market.get("yes_bid", 0) / 100.0 if market.get("yes_bid") else 0
                yes_ask = market.get("yes_ask", 0) / 100.0 if market.get("yes_ask") else 0
                print(f"\n  {title}")
                print(f"  Ticker: {ticker}")
                print(f"  Volume: {volume:,} contracts")
                print(f"  YES Price: ${yes_bid:.2f} / ${yes_ask:.2f} (bid/ask)")
        else:
            print("⚠️  No markets found")
            print("   Note: Demo API may not have live market data")
            print("   This is normal - your authentication is working correctly!")
    except Exception as e:
        print(f"⚠️  Market data test failed: {e}")
        print("   Note: Demo API may have limited endpoints available")
        print("   Your authentication is working - you can proceed with testing")
    
    # Summary
    print_section("Setup Complete!")
    
    print("\n✅ Your Kalshi API client is configured correctly!")
    print(f"\n🔧 Current Mode: {'DEMO (Practice Trading)' if demo_mode else 'LIVE (Real Money)'}")
    
    if demo_mode:
        print("\n💡 You're in DEMO mode:")
        print("   - Safe for testing without real money")
        print("   - Demo balance is virtual")
        print("   - Great for learning the system")
        print("\n   To switch to live trading:")
        print("   1. Set KALSHI_DEMO_MODE=false in .env")
        print("   2. Make sure you have real funds in your account")
    else:
        print("\n⚠️  You're in LIVE mode:")
        print("   - This uses REAL MONEY")
        print("   - All trades are executed on the live market")
        print("   - Be careful and start small")
    
    print("\nNext steps:")
    print("1. Review the config.yaml file for trading parameters")
    print("2. Check thresholds (edge_floor, slippage_buffer, etc.)")
    print("3. Start with paper trading mode: python main.py --paper-trade")
    print("4. Monitor the web dashboard at http://localhost:8080")
    
    print("\n⚠️  IMPORTANT:")
    print("- Always start with paper trading mode to test")
    print("- Test thoroughly before switching to live trading")
    print("- Monitor your positions and P&L regularly")
    print("- Understand the risks of automated trading")
    
    # Close client
    await client.close()
    
    return True


async def interactive_test():
    """Optional interactive market lookup test."""
    print_section("Interactive Market Test (Optional)")
    
    try:
        response = input("\nWould you like to test fetching a specific market? (y/n): ")
        if response.lower() != 'y':
            return
        
        ticker = input("Enter a market ticker (e.g., INXD-23DEC31-T4700): ").strip()
        if not ticker:
            print("No ticker provided, skipping")
            return
        
        api_key, api_secret, demo_mode = load_credentials()
        success, client = await test_kalshi_connection(api_key, api_secret, demo_mode)
        
        if not success or not client:
            print("❌ Could not connect to Kalshi")
            return
        
        print(f"\nFetching market: {ticker}")
        response = await client._request("GET", f"/markets/{ticker}")
        market = response.get("market", {})
        print(f"\n✓ Market found!")
        print(f"  Title: {market.get('title', 'N/A')}")
        print(f"  Ticker: {market.get('ticker', 'N/A')}")
        print(f"  Status: {market.get('status', 'N/A')}")
        print(f"  Volume: {market.get('volume', 0):,}")
        print(f"  Open Interest: {market.get('open_interest', 0):,}")
        print(f"  Close Time: {market.get('close_time', 'N/A')}")
        
        # Fetch order book
        print(f"\nFetching order book for {ticker}...")
        ob_response = await client._request("GET", f"/markets/{ticker}/orderbook")
        orderbook = ob_response.get("orderbook", {})
        yes_orders = orderbook.get("yes", [])
        
        print(f"\n✓ Order book (YES side):")
        bids = [o for o in yes_orders if o[0] == 1]  # Buy orders
        asks = [o for o in yes_orders if o[0] == 0]  # Sell orders
        
        print(f"  Bids: {len(bids)} orders")
        for bid in bids[:3]:
            price = bid[1] / 100.0
            qty = bid[2]
            print(f"    ${price:.2f} x {qty}")
        
        print(f"  Asks: {len(asks)} orders")
        for ask in asks[:3]:
            price = ask[1] / 100.0
            qty = ask[2]
            print(f"    ${price:.2f} x {qty}")
        
        await client.close()
    
    except Exception as e:
        print(f"❌ Error in interactive test: {e}")
        import traceback
        print(f"Details: {traceback.format_exc()}")


if __name__ == "__main__":
    print("""
╔═══════════════════════════════════════════════════════════╗
║                                                           ║
║          Kalshi API Setup & Testing Script               ║
║                                                           ║
╚═══════════════════════════════════════════════════════════╝
    """)
    
    # Check if .env exists
    if not os.path.exists(".env"):
        print("\n⚠️  WARNING: .env file not found")
        response = input("\nWould you like to create a .env file now? (y/n): ")
        if response.lower() == 'y':
            if os.path.exists("env_template.txt"):
                import shutil
                shutil.copy("env_template.txt", ".env")
                print("✓ Created .env file from template")
                print("\n📝 Please edit .env and add your Kalshi credentials, then run this script again")
                sys.exit(0)
            else:
                print("❌ env_template.txt not found")
                sys.exit(1)
        else:
            sys.exit(0)
    
    # Run async main function
    try:
        success = asyncio.run(main())
        
        if success:
            asyncio.run(interactive_test())
    except KeyboardInterrupt:
        print("\n\nInterrupted by user")
    except Exception as e:
        print(f"\n❌ Unexpected error: {e}")
        import traceback
        traceback.print_exc()
    
    print("\n" + "=" * 60)
    print("Done!")
    print("=" * 60 + "\n")

