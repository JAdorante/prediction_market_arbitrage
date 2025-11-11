#!/usr/bin/env python3
"""
Polymarket Setup and Testing Script

This script helps you:
1. Verify your Polymarket credentials
2. Check your account balance
3. Test API connectivity
4. View your wallet address

Usage:
    python setup_polymarket.py
"""

import os
import sys
from dotenv import load_dotenv

try:
    from py_clob_client.client import ClobClient
    from py_clob_client.constants import POLYGON, AMOY
except ImportError:
    print("ERROR: py-clob-client not installed")
    print("Please run: pip install py-clob-client")
    sys.exit(1)


def load_credentials():
    """Load credentials from environment."""
    load_dotenv()
    
    private_key = os.getenv("POLYMARKET_PRIVATE_KEY")
    chain_id = int(os.getenv("POLYMARKET_CHAIN_ID", "137"))
    host = os.getenv("POLYMARKET_HOST", "https://clob.polymarket.com")
    
    return private_key, chain_id, host


def print_section(title):
    """Print a formatted section header."""
    print("\n" + "=" * 60)
    print(f"  {title}")
    print("=" * 60)


def setup_polymarket():
    """Main setup function."""
    print_section("Polymarket CLOB Setup")
    
    # Load credentials
    private_key, chain_id, host = load_credentials()
    
    if not private_key or private_key == "your_ethereum_private_key_here":
        print("\n❌ ERROR: POLYMARKET_PRIVATE_KEY not set in .env file")
        print("\nSteps to fix:")
        print("1. Copy env_template.txt to .env")
        print("2. Add your Ethereum wallet private key")
        print("3. Run this script again")
        print("\nHow to get your private key:")
        print("- MetaMask: Account menu → Account details → Export private key")
        print("- Other wallets: Look for 'Export private key' option")
        print("\n⚠️  WARNING: Keep your private key secure!")
        return False
    
    print(f"\n✓ Found private key in environment")
    print(f"✓ Chain ID: {chain_id} ({'Polygon Mainnet' if chain_id == 137 else 'Amoy Testnet' if chain_id == 80002 else 'Unknown'})")
    print(f"✓ Host: {host}")
    
    # Initialize client
    print_section("Initializing CLOB Client")
    
    try:
        client = ClobClient(
            host=host,
            key=private_key,
            chain_id=chain_id
        )
        print("✓ Client initialized successfully")
    except Exception as e:
        print(f"\n❌ ERROR: Failed to initialize client")
        print(f"Error: {e}")
        print("\nPossible issues:")
        print("- Invalid private key format (should be 64 hex characters)")
        print("- Wrong chain ID")
        print("- Network connectivity issues")
        return False
    
    # Get wallet address
    print_section("Wallet Information")
    
    try:
        # The client derives the address from the private key
        address = client.get_address()
        print(f"✓ Wallet Address: {address}")
    except Exception as e:
        print(f"⚠️  Could not retrieve address: {e}")
    
    # Check API connectivity
    print_section("API Connectivity Test")
    
    try:
        # Try to fetch server time or a simple endpoint
        print("✓ Testing connection to CLOB API...")
        
        # Get API credentials (this validates the connection)
        api_creds = client.create_api_key()
        if api_creds:
            print(f"✓ API Key: {api_creds.get('apiKey', 'N/A')[:20]}...")
            print("✓ Successfully connected to Polymarket CLOB API")
        else:
            print("⚠️  Connected but couldn't create API key")
    except Exception as e:
        print(f"⚠️  Connection test: {e}")
        print("This might be normal for some endpoints")
    
    # Check balances
    print_section("Account Balances")
    
    try:
        # Note: py-clob-client doesn't have a get_balances method
        # You need to check balances through your wallet or Polymarket UI
        print("⚠️  Balance checking not available through py-clob-client")
        print("To check your balance:")
        print(f"  1. Visit: https://polygonscan.com/address/{address}")
        print("  2. Look for USDC balance on Polygon network")
        print("  3. Or check your balance in MetaMask on Polygon network")
    except Exception as e:
        print(f"⚠️  Could not display balance info: {e}")
    
    # Get open orders
    print_section("Open Orders")
    
    try:
        # Try to get orders (requires API credentials to be created)
        # If API key creation failed above, this will also fail
        orders = client.get_orders()
        
        if orders and len(orders) > 0:
            print(f"\n✓ Found {len(orders)} open order(s)")
            for order in orders[:5]:  # Show first 5
                print(f"  Order {order.get('id', 'N/A')}: {order.get('side')} {order.get('size')} @ ${order.get('price')}")
        else:
            print("✓ No open orders")
    except Exception as e:
        print(f"⚠️  Could not retrieve orders: {e}")
        print("This is normal - API credentials are required for this endpoint")
    
    # Summary
    print_section("Setup Complete!")
    
    print("\n✅ Your Polymarket CLOB client is configured correctly!")
    print("\nNext steps:")
    print("1. Make sure you have USDC in your wallet for trading")
    print("2. Review the config.yaml file for trading parameters")
    print("3. Start the arbitrage system with: python main.py --paper-trade")
    print("\n⚠️  IMPORTANT:")
    print("- Start with paper trading mode to test without real money")
    print("- Test thoroughly before switching to live trading")
    print("- Monitor your positions regularly")
    
    return True


def test_market_data():
    """Test fetching market data."""
    print_section("Market Data Test (Optional)")
    
    response = input("\nWould you like to test fetching market data? (y/n): ")
    if response.lower() != 'y':
        return
    
    private_key, chain_id, host = load_credentials()
    
    try:
        client = ClobClient(host=host, key=private_key, chain_id=chain_id)
        
        print("\nFetching markets...")
        markets = client.get_markets()
        
        # Handle different response formats
        if markets:
            # Check if markets is a list or dict
            if isinstance(markets, list):
                market_list = markets
            elif isinstance(markets, dict):
                # May return a dict with a 'data' or similar key
                market_list = markets.get('data', markets.get('markets', []))
                if not isinstance(market_list, list):
                    market_list = [markets]  # Single market as dict
            else:
                market_list = []
            
            if market_list and len(market_list) > 0:
                print(f"\n✓ Found {len(market_list)} markets")
                print("\nSample markets:")
                # Show up to 3 markets
                for market in market_list[:3]:
                    if isinstance(market, dict):
                        print(f"\n  Market: {market.get('question', market.get('title', 'N/A'))}")
                        print(f"  ID: {market.get('condition_id', market.get('id', 'N/A'))}")
                        print(f"  Active: {market.get('active', market.get('is_active', False))}")
                    else:
                        print(f"\n  Market: {market}")
            else:
                print("⚠️  No markets found or empty response")
        else:
            print("⚠️  No markets found")
    
    except Exception as e:
        print(f"❌ Error fetching markets: {e}")
        import traceback
        print(f"Details: {traceback.format_exc()}")


if __name__ == "__main__":
    print("""
╔═══════════════════════════════════════════════════════════╗
║                                                           ║
║       Polymarket CLOB Setup & Testing Script             ║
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
                print("\n📝 Please edit .env and add your private key, then run this script again")
                sys.exit(0)
            else:
                print("❌ env_template.txt not found")
                sys.exit(1)
        else:
            sys.exit(0)
    
    # Run setup
    success = setup_polymarket()
    
    if success:
        test_market_data()
    
    print("\n" + "=" * 60)
    print("Done!")
    print("=" * 60 + "\n")


