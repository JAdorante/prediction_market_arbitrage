"""
Main Orchestrator for Prediction Market Arbitrage System

Coordinates all services: ingestion, matching, arb detection, execution, monitoring, and web UI.
"""

import asyncio
import argparse
import signal
import sys
from datetime import datetime

from services.ingest_polymarket import PolymarketIngestService
from services.ingest_kalshi import KalshiIngestService
from services.matcher import MarketMatcher
from services.fee_calculator import KalshiFeeCalculator
from services.arb_engine import ArbitrageEngine
from services.executor_polymarket import PolymarketExecutor
from services.executor_kalshi import KalshiExecutor
from services.execution_coordinator import ExecutionCoordinator
from services.monitor import PortfolioMonitor
from services.database import DatabaseService
from services.web_server import WebServer
from utils.logger import setup_logging, get_logger
from utils.config_loader import load_config, get_config


class ArbitrageSystem:
    """
    Main orchestrator for the arbitrage system.
    """
    
    def __init__(self, args):
        self.args = args
        self.logger = get_logger("main")
        
        # Services
        self.database = None
        self.polymarket_ingest = None
        self.kalshi_ingest = None
        self.matcher = None
        self.fee_calculator = None
        self.arb_engine = None
        self.polymarket_executor = None
        self.kalshi_executor = None
        self.execution_coordinator = None
        self.monitor = None
        self.web_server = None
        
        # State
        self.running = False
        self.matched_pairs = []
        
        self.logger.info("Arbitrage system initialized")
    
    async def initialize(self):
        """Initialize all services."""
        self.logger.info("Initializing services...")
        
        # Database
        self.logger.info("Setting up database...")
        self.database = DatabaseService()
        await self.database.initialize_schema()
        
        # Ingestion services
        self.logger.info("Starting ingestion services...")
        
        # Log poll intervals for transparency
        poll_interval = get_config("rate_limiting.market_poll_interval", 5)
        self.logger.info(f"Using market poll interval: {poll_interval}s")
        
        self.polymarket_ingest = PolymarketIngestService()
        await self.polymarket_ingest.start()
        
        self.kalshi_ingest = KalshiIngestService()
        await self.kalshi_ingest.start()
        
        # Wait a moment for initial data fetch
        await asyncio.sleep(2)
        
        # Market matcher
        self.logger.info("Initializing market matcher...")
        self.matcher = MarketMatcher()
        
        # Initial market matching
        self.logger.info("Performing initial market matching...")
        pm_markets = self.polymarket_ingest.get_markets()
        k_markets = self.kalshi_ingest.get_markets()
        
        self.logger.info(f"Found {len(pm_markets)} Polymarket markets, {len(k_markets)} Kalshi markets")
        
        # Log WARN if either venue has zero markets
        if len(pm_markets) == 0:
            self.logger.warning(
                "Zero Polymarket markets fetched. Check:\n"
                "  - Network connectivity to Polymarket API\n"
                "  - API endpoint availability\n"
                "  - Market parsing logic"
            )
        
        if len(k_markets) == 0:
            self.logger.warning(
                "Zero Kalshi markets fetched. Check:\n"
                "  - Kalshi API credentials and demo mode setting\n"
                "  - Network connectivity to Kalshi API\n"
                "  - API endpoint availability"
            )
        
        self.matched_pairs = self.matcher.match_markets(pm_markets, k_markets)
        
        self.logger.info(f"Created {len(self.matched_pairs)} matched pairs")
        
        # Save matched pairs to database
        for pair in self.matched_pairs:
            await self.database.save_matched_pair(pair)
        
        # Fee calculator
        self.logger.info("Initializing fee calculator...")
        self.fee_calculator = KalshiFeeCalculator()
        
        # Arbitrage engine
        self.logger.info("Initializing arbitrage engine...")
        self.arb_engine = ArbitrageEngine(
            self.fee_calculator,
            self.polymarket_ingest,
            self.kalshi_ingest
        )
        
        # Executors
        self.logger.info("Initializing executors...")
        self.polymarket_executor = PolymarketExecutor()
        self.kalshi_executor = KalshiExecutor()
        
        # Execution coordinator
        self.logger.info("Initializing execution coordinator...")
        self.execution_coordinator = ExecutionCoordinator(
            self.polymarket_executor,
            self.kalshi_executor,
            self.database
        )
        
        # Portfolio monitor
        self.logger.info("Initializing portfolio monitor...")
        self.monitor = PortfolioMonitor(
            self.database,
            self.polymarket_ingest,
            self.kalshi_ingest,
            self.execution_coordinator
        )
        await self.monitor.start()
        
        # Web server
        self.logger.info("Initializing web server...")
        self.web_server = WebServer(
            self.arb_engine,
            self.monitor,
            self.execution_coordinator,
            self.database
        )
        await self.web_server.start(port=self.args.web_port)
        
        self.logger.info("All services initialized successfully")
    
    async def run_arbitrage_loop(self):
        """Main arbitrage detection and execution loop."""
        poll_interval = get_config("rate_limiting.market_poll_interval", 60)
        
        self.logger.info(f"Starting arbitrage loop (poll interval: {poll_interval}s)")
        
        while self.running:
            try:
                # Refresh market matching
                self.logger.debug("Refreshing market matches...")
                pm_markets = self.polymarket_ingest.get_markets()
                k_markets = self.kalshi_ingest.get_markets()
                
                if pm_markets and k_markets:
                    self.matched_pairs = self.matcher.refresh_pairs(self.matched_pairs)
                
                # Find opportunities
                self.logger.debug(f"Scanning {len(self.matched_pairs)} pairs for opportunities...")
                opportunities = self.arb_engine.find_opportunities(self.matched_pairs)
                
                # Rank opportunities
                ranked_opportunities = self.arb_engine.rank_opportunities(opportunities)
                
                # Update web server with current opportunities
                self.web_server.update_opportunities(ranked_opportunities)
                
                if ranked_opportunities:
                    self.logger.info(f"Found {len(ranked_opportunities)} opportunities")
                    
                    # Log top opportunities
                    for i, opp in enumerate(ranked_opportunities[:5], 1):
                        self.logger.info(
                            f"  #{i}: {opp.pair.market_a.title[:40]}... | "
                            f"Net edge: {opp.net_edge * 100:.2f}¢ | "
                            f"Expected PnL: ${opp.expected_pnl:.2f}"
                        )
                    
                    # Auto-execute top opportunity if enabled
                    if self.args.auto_execute and ranked_opportunities:
                        top_opp = ranked_opportunities[0]
                        
                        self.logger.info(
                            f"Auto-executing top opportunity: "
                            f"${top_opp.expected_pnl:.2f} PnL"
                        )
                        
                        # Execute (paper trade by default)
                        trade_a, trade_b = await self.execution_coordinator.execute_arbitrage(
                            top_opp,
                            is_paper_trade=self.args.paper_trade
                        )
                        
                        if trade_a and trade_b:
                            self.logger.info(
                                f"Execution successful: "
                                f"Net PnL ${trade_a.net_pnl + trade_b.net_pnl:.2f}"
                            )
                            
                            # Mark as executed for cool-down
                            self.arb_engine.mark_executed(top_opp)
                        else:
                            self.logger.warning("Execution failed")
                
                # Wait before next iteration
                await asyncio.sleep(poll_interval)
            
            except asyncio.CancelledError:
                break
            except Exception as e:
                self.logger.error(f"Error in arbitrage loop: {e}", exc_info=True)
                await asyncio.sleep(5)
        
        self.logger.info("Arbitrage loop stopped")
    
    async def shutdown(self):
        """Gracefully shutdown all services."""
        self.logger.info("Shutting down system...")
        self.running = False
        
        # Stop services
        if self.monitor:
            await self.monitor.stop()
        
        if self.web_server:
            await self.web_server.stop()
        
        if self.polymarket_ingest:
            await self.polymarket_ingest.stop()
        
        if self.kalshi_ingest:
            await self.kalshi_ingest.stop()
        
        if self.polymarket_executor:
            await self.polymarket_executor.close()
        
        if self.kalshi_executor:
            await self.kalshi_executor.close()
        
        if self.database:
            await self.database.close()
        
        self.logger.info("Shutdown complete")
    
    async def run(self):
        """Run the system."""
        try:
            # Initialize
            await self.initialize()
            
            # Start running
            self.running = True
            
            # Run main loop
            await self.run_arbitrage_loop()
        
        except KeyboardInterrupt:
            self.logger.info("Received interrupt signal")
        except Exception as e:
            self.logger.error(f"Fatal error: {e}", exc_info=True)
        finally:
            await self.shutdown()


def parse_args():
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description="Prediction Market Arbitrage System"
    )
    
    parser.add_argument(
        "--config",
        default="config.yaml",
        help="Path to config.yaml file (default: config.yaml)"
    )
    
    # Create mutually exclusive group for paper-trade flag
    paper_trade_group = parser.add_mutually_exclusive_group()
    paper_trade_group.add_argument(
        "--paper-trade",
        action="store_true",
        dest="paper_trade",
        help="Enable paper trading mode (default)"
    )
    paper_trade_group.add_argument(
        "--no-paper-trade",
        action="store_false",
        dest="paper_trade",
        help="Disable paper trading mode (live trading)"
    )
    parser.set_defaults(paper_trade=True)
    
    parser.add_argument(
        "--auto-execute",
        action="store_true",
        default=False,
        help="Automatically execute top opportunity (default: False)"
    )
    
    parser.add_argument(
        "--web-port",
        type=int,
        default=8080,
        help="Web server port (default: 8080)"
    )
    
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Logging level (default: INFO)"
    )
    
    return parser.parse_args()


async def main():
    """Main entry point."""
    # Parse arguments
    args = parse_args()
    
    # Setup logging
    setup_logging(level=args.log_level)
    logger = get_logger("main")
    
    logger.info("=" * 60)
    logger.info("Prediction Market Arbitrage System")
    logger.info("=" * 60)
    logger.info(f"Config file: {args.config}")
    logger.info(f"Paper trade mode: {args.paper_trade}")
    logger.info(f"Auto-execute: {args.auto_execute}")
    logger.info(f"Web port: {args.web_port}")
    logger.info(f"Log level: {args.log_level}")
    logger.info("=" * 60)
    
    # Load configuration
    try:
        load_config(args.config)
        logger.info("Configuration loaded successfully")
    except Exception as e:
        logger.error(f"Failed to load configuration: {e}")
        sys.exit(1)
    
    # Create and run system
    system = ArbitrageSystem(args)
    
    # Setup signal handlers for graceful shutdown (Unix only)
    try:
        loop = asyncio.get_event_loop()
        
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(
                sig,
                lambda: asyncio.create_task(system.shutdown())
            )
    except (NotImplementedError, AttributeError):
        # Signal handlers not supported on Windows
        logger.info("Signal handlers not available on this platform (Windows)")
    
    # Run
    try:
        await system.run()
    except Exception as e:
        logger.error(f"System error: {e}", exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    # Run main coroutine
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nInterrupted by user")
    except Exception as e:
        print(f"Fatal error: {e}")
        sys.exit(1)

