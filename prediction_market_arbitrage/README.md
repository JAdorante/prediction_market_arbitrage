# Prediction Market Arbitrage System

A comprehensive cross-venue arbitrage engine for prediction markets, focusing on Polymarket and Kalshi. The system discovers matched markets using NLP embeddings, computes fee-aware arbitrage edges, executes atomic cross-venue trades, and monitors positions for convergence-based exits.

## Features

- **Multi-Venue Ingestion**: REST and WebSocket clients for Polymarket and Kalshi
- **Intelligent Matching**: NLP-based market pairing using sentence transformers
- **Fee-Aware Calculation**: Handles Kalshi's price-dependent fees and Polymarket gas estimates
- **Atomic Execution**: Coordinated cross-venue order placement with rollback on failures
- **Position Monitoring**: Tracks PnL and triggers convergence-based exits
- **Web Dashboard**: Real-time visualization of opportunities and portfolio metrics
- **Paper Trading**: Risk-free testing with simulated execution

## Architecture Overview

```
┌─────────────────┐     ┌─────────────────┐
│  Polymarket     │     │     Kalshi      │
│  REST + WS      │     │   REST + WS     │
└────────┬────────┘     └────────┬────────┘
         │                       │
         └───────┬───────────────┘
                 │
         ┌───────▼──────────┐
         │  Market Matcher   │
         │  (NLP Embeddings) │
         └───────┬──────────┘
                 │
         ┌───────▼──────────┐
         │  Arbitrage Engine │
         │  (Edge Detection) │
         └───────┬──────────┘
                 │
    ┌────────────┼────────────┐
    │                         │
┌───▼────────┐        ┌──────▼─────┐
│ Execution  │        │  Portfolio  │
│ Coordinator│        │   Monitor   │
└────┬───────┘        └──────┬─────┘
     │                       │
     └───────┬───────────────┘
             │
     ┌───────▼──────────┐
     │   Database        │
     │   (SQLite)        │
     └───────┬──────────┘
             │
     ┌───────▼──────────┐
     │  Web Dashboard    │
     │  (aiohttp + HTML) │
     └──────────────────┘
```

## Setup

### Prerequisites
- Python 3.10 or higher
- API credentials for Polymarket and Kalshi

### Installation

1. **Clone the repository**
   ```bash
   git clone <repository-url>
   cd prediction_market_arbitrage
   ```

2. **Install dependencies**
   ```bash
   pip install -r requirements.txt
   ```

3. **Configure credentials**
   ```bash
   cp .env.example .env
   # Edit .env and add your API credentials
   ```

4. **Review configuration**
   Edit `config.yaml` to adjust thresholds, rate limits, and other parameters.

5. **Create required directories**
   ```bash
   mkdir -p data logs
   ```

## Running the System

### Basic Usage

Start the system in paper trading mode:
```bash
python main.py
```

Access the web dashboard at `http://localhost:8080`

### Command-Line Options

```bash
python main.py [OPTIONS]

Options:
  --config CONFIG           Path to config.yaml (default: config.yaml)
  --paper-trade            Enable paper trading mode (default: True)
  --auto-execute           Automatically execute top opportunity (default: False)
  --web-port PORT          Web server port (default: 8080)
  --log-level LEVEL        Logging level: DEBUG, INFO, WARNING, ERROR (default: INFO)
```

### Examples

**Paper trading with auto-execution:**
```bash
python main.py --paper-trade --auto-execute
```

**Live trading (use with caution):**
```bash
python main.py --no-paper-trade --log-level DEBUG
```

**Custom port:**
```bash
python main.py --web-port 9000
```

## Configuration

### config.yaml Structure

**Thresholds**
- `edge_floor`: Minimum net edge (cents) to execute trades
- `slippage_buffer`: Expected slippage percentage (e.g., 0.02 = 2%)
- `take_profit_threshold`: Minimum PnL ($) to trigger convergence exit
- `convergence_epsilon`: Price convergence tolerance (cents)

**Rate Limiting**
- `market_poll_interval`: Seconds between market data refreshes
- `cool_down_per_market`: Seconds before re-trading same market
- `max_requests_per_second`: API rate limit

**Matching**
- `similarity_threshold`: Minimum cosine similarity for market pairing (0-1)
- `embedding_model`: Sentence transformer model name
- `max_pairs_per_market`: Limit matches per market
- `require_resolution_source_match`: Enforce same resolution source

**Execution**
- `paper_trade_mode`: Enable paper trading (recommended for testing)
- `auto_execute_top_opportunity`: Auto-execute best opportunity
- `max_position_size`: Maximum contracts per trade
- `atomic_execution_timeout`: Seconds to wait for both legs

**Fees**
- `kalshi_fee_table_path`: Path to Kalshi fee schedule JSON
- `polymarket_gas_estimate`: Estimated gas cost ($) for Polymarket

**Web Server**
- `host`: Bind address (0.0.0.0 for all interfaces)
- `port`: Web server port
- `enable_cors`: Enable CORS for development

**Monitoring**
- `convergence_check_interval`: Seconds between convergence checks
- `alert_on_large_slippage_threshold`: Slippage alert threshold
- `alert_on_negative_pnl_threshold`: Negative PnL alert threshold ($)

### Environment Variable Overrides

Any config.yaml setting can be overridden using environment variables with the `ARB_` prefix:

```bash
export ARB_THRESHOLDS_EDGE_FLOOR=1.0
export ARB_EXECUTION_MAX_POSITION_SIZE=50
export ARB_WEB_SERVER_PORT=9000
```

## API Endpoints

The web server provides the following REST API:

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/` | GET | Serve dashboard HTML |
| `/api/opportunities` | GET | List current arbitrage opportunities |
| `/api/portfolio` | GET | Get portfolio summary (PnL, positions, metrics) |
| `/api/positions` | GET | List open positions with unrealized PnL |
| `/api/execute` | POST | Execute an arbitrage opportunity |
| `/api/unwind/{pair_id}` | POST | Manually unwind a position |
| `/api/config` | GET | Get sanitized configuration |

### Example API Usage

**Get opportunities:**
```bash
curl http://localhost:8080/api/opportunities
```

**Get portfolio summary:**
```bash
curl http://localhost:8080/api/portfolio
```

**Execute opportunity:**
```bash
curl -X POST http://localhost:8080/api/execute \
  -H "Content-Type: application/json" \
  -d '{"pair_id": "market_a_market_b"}'
```

## Fee Calculation

### Kalshi Fee Formula

Kalshi uses price-dependent fees (effective October 2025):

```
fee = ceil(multiplier × contracts × price × (1 - price))
```

- **Default taker fee**: 7% (0.07 multiplier)
- **Default maker fee**: 1.75% (0.0175 multiplier)
- **Special markets** (S&P 500, Nasdaq 100): 3.5% taker fee

The fee calculator automatically selects the correct multiplier based on market ticker.

### Polymarket Fees

Polymarket has no trading fees, only gas costs (estimated in config).

## Market Matching

The matcher uses sentence transformers to compute semantic similarity between market titles and descriptions:

1. Markets are embedded using `all-MiniLM-L6-v2` model
2. Cosine similarity is computed between all cross-venue pairs
3. Pairs above threshold are filtered by resolution source and time
4. Allowlisted categories receive a similarity boost

**Resolution Compatibility:**
- Same resolution source (e.g., both use "Associated Press")
- Resolution times within 7 days of each other

## Execution Flow

### Atomic Leg Handling

1. Opportunity detected with positive net edge
2. Create IOC (Immediate-Or-Cancel) orders for both venues
3. Submit both orders concurrently
4. Wait for fills with timeout
5. If both fill: record trades, persist to database
6. If one fails: immediately cancel the other (rollback)
7. Mark executed for cool-down period

### Convergence Detection

The monitor continuously checks open positions:

1. Calculate unrealized PnL (mark-to-market)
2. Check if price spread < convergence_epsilon
3. If converged and PnL ≥ threshold: unwind position
4. Create closing orders (opposite side)
5. Execute closing orders atomically
6. Update trades as settled with realized PnL

## Database Schema

### Tables

**markets**: Market metadata from both venues
- Columns: id, venue, title, description, resolution_source, resolution_time, is_active, metadata_json

**matched_pairs**: Matched market pairs
- Columns: id, market_a_id, market_b_id, venue_a, venue_b, similarity_score, outcome_mapping_json, is_active, is_allowlisted

**trades**: Executed trades
- Columns: id, pair_id, order_id, market_id, venue, outcome, side, price, quantity, fees, gross_pnl, net_pnl, is_paper_trade, executed_at, settled_at

**order_books_snapshot**: Historical order book data
- Columns: id, market_id, venue, outcome, snapshot_json, timestamp

## Paper Trading

Paper trading mode simulates execution without real API calls:

- Orders are marked as filled immediately
- Trades are saved with `is_paper_trade=True` flag
- PnL is calculated using simulated prices
- Useful for testing strategies risk-free

To enable paper trading:
```bash
python main.py --paper-trade
```

Or set in config.yaml:
```yaml
execution:
  paper_trade_mode: true
```

## Monitoring & Alerts

The system logs alerts for:

- Large slippage (> 5% by default)
- Negative PnL below threshold (-$10 by default)
- Failed order executions
- WebSocket disconnections
- Rate limit violations

Alerts are logged to console and JSON log files in `logs/` directory.

## Troubleshooting

### Authentication Failures

**Polymarket:**
- Verify API key and private key in `.env`
- Check CLOB API dashboard for key status

**Kalshi:**
- Ensure API secret is valid RSA private key in PEM format
- For demo mode, use demo API credentials
- Verify KALSHI_DEMO_MODE is set correctly

### WebSocket Disconnects

- Check network connectivity
- Verify rate limits not exceeded
- Review logs for specific error messages
- System auto-reconnects on disconnect

### Rate Limits

- Increase `market_poll_interval` in config
- Reduce `max_requests_per_second`
- Implement exponential backoff (built-in)

### No Opportunities Found

- Lower `similarity_threshold` for more matches
- Reduce `edge_floor` to capture smaller edges
- Check that markets are active on both venues
- Review logs for matching errors

## Project Structure

```
prediction_market_arbitrage/
├── data/
│   ├── allowlist.json           # Allowlisted market categories
│   ├── kalshi_fees.json         # Kalshi fee schedule
│   └── arbitrage.db             # SQLite database
├── logs/                        # JSON log files
├── models/
│   ├── market.py                # Market data models
│   ├── order_book.py            # Order book models
│   ├── matched_pair.py          # Matched pair models
│   ├── order.py                 # Order models
│   └── trade.py                 # Trade models
├── services/
│   ├── ingest_polymarket.py     # Polymarket ingestion
│   ├── ingest_kalshi.py         # Kalshi ingestion
│   ├── matcher.py               # Market matching
│   ├── fee_calculator.py        # Fee calculation
│   ├── arb_engine.py            # Arbitrage detection
│   ├── executor_polymarket.py   # Polymarket execution
│   ├── executor_kalshi.py       # Kalshi execution
│   ├── execution_coordinator.py # Atomic execution
│   ├── monitor.py               # Portfolio monitoring
│   ├── database.py              # Database service
│   └── web_server.py            # Web server & API
├── ui/
│   └── dashboard.html           # Web dashboard
├── utils/
│   ├── logger.py                # Logging utilities
│   └── config_loader.py         # Configuration loading
├── main.py                      # Main orchestrator
├── config.yaml                  # Configuration file
├── .env                         # Environment variables (gitignored)
├── .env.example                 # Environment template
├── requirements.txt             # Python dependencies
└── README.md                    # This file
```

## Testing

Paper trading mode is recommended for initial testing:

1. Start system with `--paper-trade` flag
2. Monitor dashboard at `http://localhost:8080`
3. Review logs in `logs/` directory
4. Check database for simulated trades
5. Verify PnL calculations and fee estimates

## License

MIT License (to be finalized)

## Contributing

Contributions welcome! Please:
1. Fork the repository
2. Create a feature branch
3. Make your changes with tests
4. Submit a pull request

## Support

For issues and questions:
- GitHub Issues: [repository-url]/issues
- Documentation: This README

## Disclaimer

This software is for educational and research purposes only. Use at your own risk. The authors are not responsible for any financial losses incurred through use of this system. Always test thoroughly in paper trading mode before live trading.


