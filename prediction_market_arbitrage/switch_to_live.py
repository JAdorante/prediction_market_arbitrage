#!/usr/bin/env python3
"""
Switch Kalshi API to Live Trading Mode

This script updates your .env file to set KALSHI_DEMO_MODE=false
"""

import os
import sys


def update_env_file():
    """Update .env file to enable live trading."""
    env_path = ".env"
    
    if not os.path.exists(env_path):
        print("❌ .env file not found!")
        return False
    
    # Read current .env file
    with open(env_path, 'r') as f:
        lines = f.readlines()
    
    # Update or add KALSHI_DEMO_MODE
    updated = False
    new_lines = []
    
    for line in lines:
        if line.strip().startswith('KALSHI_DEMO_MODE'):
            # Update existing line
            new_lines.append('KALSHI_DEMO_MODE=false\n')
            updated = True
            print(f"✓ Updated: {line.strip()} → KALSHI_DEMO_MODE=false")
        else:
            new_lines.append(line)
    
    # If not found, add it
    if not updated:
        new_lines.append('\nKALSHI_DEMO_MODE=false\n')
        print("✓ Added: KALSHI_DEMO_MODE=false")
    
    # Write back to file
    with open(env_path, 'w') as f:
        f.writelines(new_lines)
    
    print("\n✅ .env file updated successfully!")
    return True


def main():
    """Main function."""
    print("""
╔══════════════════════════════════════════════════════════════════╗
║                                                                  ║
║          Switch to Live Trading Mode                             ║
║                                                                  ║
╚══════════════════════════════════════════════════════════════════╝
    """)
    
    print("⚠️  WARNING: LIVE TRADING MODE USES REAL MONEY! ⚠️\n")
    print("This will configure your system to use:")
    print("  • Real Kalshi API (api.elections.kalshi.com)")
    print("  • Real money in your account")
    print("  • Real trades that cannot be undone")
    print("\n" + "=" * 70)
    
    response = input("\nAre you sure you want to enable LIVE trading? (type 'YES' to confirm): ")
    
    if response.strip().upper() != "YES":
        print("\n❌ Cancelled. Staying in demo mode.")
        return
    
    print("\n" + "=" * 70)
    print("  Updating Configuration")
    print("=" * 70)
    
    if update_env_file():
        print("\n" + "=" * 70)
        print("  Next Steps")
        print("=" * 70)
        print("\n1. Run: python debug_kalshi_auth.py")
        print("   This will verify your live credentials work")
        print("\n2. Review config.yaml settings:")
        print("   - Check min_edge_floor (minimum profit threshold)")
        print("   - Check max_position_size (maximum $ per trade)")
        print("   - Check slippage_buffer (price protection)")
        print("\n3. Start with paper trading to test:")
        print("   python main.py --paper-trade")
        print("\n4. When ready for real trading:")
        print("   python main.py")
        print("\n⚠️  IMPORTANT REMINDERS:")
        print("  • Start with small position sizes")
        print("  • Monitor the dashboard closely")
        print("  • Understand that you can lose money")
        print("  • Test thoroughly in paper trading first")
        print("  • You are responsible for all trades")
    else:
        print("\n❌ Failed to update .env file")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n\nCancelled by user")
    except Exception as e:
        print(f"\n❌ Error: {e}")

