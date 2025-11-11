# Polymarket CLOB Setup Guide

This guide will help you set up your Polymarket credentials for the arbitrage system.

## Quick Setup Steps

### 1. Install Dependencies

```bash
pip install -r requirements.txt
```

This will install `py-clob-client` and all other required packages.

### 2. Get Your Ethereum Private Key

You need the private key from your Ethereum wallet (the same one you use for Polymarket trading).

**From MetaMask:**
1. Open MetaMask browser extension
2. Click the account icon → Account details
3. Click "Export Private Key"
4. Enter your MetaMask password
5. Copy the private key (64 hex characters)

**From Other Wallets:**
- Look for "Export Private Key" or "Show Private Key" option
- Make sure it's the wallet you use on Polygon network

⚠️ **SECURITY WARNING:**
- NEVER share your private key with anyone
- NEVER commit your private key to version control
- Keep your `.env` file secure

### 3. Create Your `.env` File

Copy the template to create your `.env` file:

```bash
# On Windows (PowerShell)
Copy-Item env_template.txt .env

# On Windows (Command Prompt)
copy env_template.txt .env

# On Mac/Linux
cp env_template.txt .env
```

### 4. Edit Your `.env` File

Open `.env` in a text editor and add your credentials:

```bash
# Required: Your Ethereum wallet private key (without 0x prefix)
POLYMARKET_PRIVATE_KEY=your_64_character_hex_private_key_here

# Chain ID (137 for mainnet, 80002 for testnet)
POLYMARKET_CHAIN_ID=137

# Optional: Custom API host
# POLYMARKET_HOST=https://clob.polymarket.com
```

### 5. Test Your Setup

Run the setup script to verify everything works:

```bash
python setup_polymarket.py
```

This script will:
- ✅ Verify your credentials
- ✅ Show your wallet address
- ✅ Test API connectivity
- ✅ Display your account balances
- ✅ Show any open orders

## Understanding the Components

### What is py-clob-client?

`py-clob-client` is the official Polymarket Python SDK that:
- Handles ECDSA signature authentication automatically
- Manages API requests to the CLOB (Central Limit Order Book)
- Provides typed interfaces for orders, markets, and trades
- Derives your API credentials from your private key

### What Changed in Your Codebase?

1. **`requirements.txt`**: Added `py-clob-client>=0.20.0`

2. **`services/executor_polymarket.py`**: Updated to use `ClobClient`
   - Removed placeholder authentication code
   - Uses proper ECDSA signing via py-clob-client
   - Simplified order placement, cancellation, and status checking

3. **New Files:**
   - `env_template.txt`: Template for your credentials
   - `setup_polymarket.py`: Testing script
   - `POLYMARKET_SETUP_GUIDE.md`: This guide

## Configuration Options

### Chain IDs

- **137** - Polygon Mainnet (production trading)
- **80002** - Amoy Testnet (for testing)

### API Hosts

Default: `https://clob.polymarket.com`

You typically don't need to change this unless using a custom endpoint.

## Troubleshooting

### "Client not initialized" Error

**Cause:** Private key not found or invalid

**Fix:**
1. Check `.env` file exists
2. Verify `POLYMARKET_PRIVATE_KEY` is set
3. Ensure private key is 64 hex characters (no `0x` prefix)
4. Run `python setup_polymarket.py` to diagnose

### "Invalid signature" Error

**Cause:** Wrong private key or chain ID mismatch

**Fix:**
1. Verify you're using the correct wallet's private key
2. Check `POLYMARKET_CHAIN_ID` matches your network (137 for mainnet)
3. Ensure your wallet has been used on Polymarket before

### "Insufficient balance" Error

**Cause:** No USDC in your wallet

**Fix:**
1. Deposit USDC to your Polygon wallet
2. Make sure it's on Polygon network (not Ethereum mainnet)
3. Check balance with `python setup_polymarket.py`

### Connection Timeout

**Cause:** Network or API issues

**Fix:**
1. Check your internet connection
2. Try again in a few moments
3. Verify `POLYMARKET_HOST` is correct

## Testing Before Live Trading

**ALWAYS test in paper trading mode first:**

```bash
python main.py --paper-trade
```

This simulates trades without using real money.

## Next Steps

Once setup is complete:

1. ✅ Review `config.yaml` for trading parameters
2. ✅ Test with paper trading: `python main.py --paper-trade`
3. ✅ Monitor the web dashboard: `http://localhost:8080`
4. ✅ Check logs in `logs/` directory
5. ✅ Only switch to live trading after thorough testing

## Getting Help

If you encounter issues:

1. Run `python setup_polymarket.py` for diagnostics
2. Check the logs in `logs/` directory
3. Review the main `README.md` for system documentation
4. Verify your credentials are correct

## Security Best Practices

- ✅ Use a dedicated trading wallet with limited funds
- ✅ Never commit `.env` to version control
- ✅ Rotate your private key if compromised
- ✅ Monitor your positions regularly
- ✅ Start with small position sizes
- ✅ Use paper trading mode for testing

## Additional Resources

- [Polymarket CLOB Docs](https://docs.polymarket.com)
- [py-clob-client GitHub](https://github.com/Polymarket/py-clob-client)
- [Polygon Network](https://polygon.technology)


