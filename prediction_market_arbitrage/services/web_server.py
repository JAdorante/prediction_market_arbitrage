"""
Web Server Service

Provides HTTP API endpoints and serves the dashboard UI.
"""

import json
from pathlib import Path
from typing import Dict, Any

from aiohttp import web

from utils.logger import get_logger
from utils.config_loader import get_config


class WebServer:
    """
    Lightweight web server using aiohttp for dashboard and API.
    """
    
    def __init__(
        self,
        arb_engine,
        monitor,
        execution_coordinator,
        database
    ):
        self.logger = get_logger("web_server")
        
        self.arb_engine = arb_engine
        self.monitor = monitor
        self.execution_coordinator = execution_coordinator
        self.database = database
        
        # Config
        self.host = get_config("web_server.host", "0.0.0.0")
        self.port = get_config("web_server.port", 8080)
        self.enable_cors = get_config("web_server.enable_cors", True)
        
        # Store current opportunities (updated by main loop)
        self.current_opportunities = []
        
        # Create app
        self.app = web.Application(middlewares=[self._logging_middleware])
        self._setup_routes()
        
        self.runner = None
        
        self.logger.info(f"Web server initialized (host: {self.host}, port: {self.port})")
    
    def _setup_routes(self):
        """Configure HTTP routes."""
        self.app.router.add_get('/', self._handle_index)
        self.app.router.add_get('/api/opportunities', self._handle_get_opportunities)
        self.app.router.add_get('/api/portfolio', self._handle_get_portfolio)
        self.app.router.add_get('/api/positions', self._handle_get_positions)
        self.app.router.add_post('/api/execute', self._handle_execute)
        self.app.router.add_post('/api/unwind/{pair_id}', self._handle_unwind)
        self.app.router.add_get('/api/config', self._handle_get_config)
    
    @web.middleware
    async def _logging_middleware(self, request, handler):
        """Middleware to log all requests."""
        self.logger.debug(f"{request.method} {request.path}")
        
        # Handle CORS
        if self.enable_cors:
            response = await handler(request)
            response.headers['Access-Control-Allow-Origin'] = '*'
            response.headers['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
            response.headers['Access-Control-Allow-Headers'] = 'Content-Type'
            return response
        
        return await handler(request)
    
    async def _handle_index(self, request):
        """Serve dashboard HTML."""
        try:
            ui_path = Path(__file__).parent.parent / 'ui' / 'dashboard.html'
            
            if not ui_path.exists():
                return web.Response(text="Dashboard not found", status=404)
            
            with open(ui_path, 'r') as f:
                html_content = f.read()
            
            return web.Response(text=html_content, content_type='text/html')
        
        except Exception as e:
            self.logger.error(f"Error serving dashboard: {e}")
            return web.Response(text="Internal server error", status=500)
    
    async def _handle_get_opportunities(self, request):
        """
        GET /api/opportunities
        
        Returns list of current arbitrage opportunities.
        """
        try:
            # Return stored opportunities (updated by main loop)
            opportunities_data = [opp.to_dict() for opp in self.current_opportunities]
            
            return web.json_response(opportunities_data)
        
        except Exception as e:
            self.logger.error(f"Error fetching opportunities: {e}")
            return web.json_response(
                {"error": str(e)},
                status=500
            )
    
    async def _handle_get_portfolio(self, request):
        """
        GET /api/portfolio
        
        Returns portfolio summary with PnL metrics.
        """
        try:
            summary = await self.monitor.get_portfolio_summary()
            return web.json_response(summary)
        
        except Exception as e:
            self.logger.error(f"Error fetching portfolio: {e}")
            return web.json_response(
                {"error": str(e)},
                status=500
            )
    
    async def _handle_get_positions(self, request):
        """
        GET /api/positions
        
        Returns list of open positions with unrealized PnL.
        """
        try:
            positions = await self.monitor.get_open_positions()
            
            # Format positions for response
            positions_data = []
            for pair_id, trades in positions.items():
                unrealized_pnl = await self.monitor.calculate_unrealized_pnl(pair_id, trades)
                
                positions_data.append({
                    "pair_id": pair_id,
                    "trade_count": len(trades),
                    "quantity": sum(t.quantity for t in trades),
                    "unrealized_pnl": unrealized_pnl,
                    "entry_prices": ", ".join(f"${t.price:.2f}" for t in trades[:2]),
                    "time_held": self._format_time_held(trades[0].executed_at) if trades else "N/A"
                })
            
            return web.json_response(positions_data)
        
        except Exception as e:
            self.logger.error(f"Error fetching positions: {e}")
            return web.json_response(
                {"error": str(e)},
                status=500
            )
    
    def _format_time_held(self, executed_at):
        """Format time held for display."""
        from datetime import datetime
        
        if isinstance(executed_at, str):
            executed_at = datetime.fromisoformat(executed_at)
        
        delta = datetime.utcnow() - executed_at
        
        hours = delta.total_seconds() / 3600
        if hours < 1:
            return f"{int(delta.total_seconds() / 60)}m"
        elif hours < 24:
            return f"{int(hours)}h"
        else:
            return f"{int(hours / 24)}d"
    
    async def _handle_execute(self, request):
        """
        POST /api/execute
        
        Execute an arbitrage opportunity.
        
        Body:
            {
                "pair_id": "market_a_market_b"
            }
        """
        try:
            data = await request.json()
            pair_id = data.get("pair_id")
            
            if not pair_id:
                return web.json_response(
                    {"success": False, "error": "pair_id required"},
                    status=400
                )
            
            # Find opportunity
            opportunity = None
            for opp in self.current_opportunities:
                if f"{opp.pair.market_a.id}_{opp.pair.market_b.id}" == pair_id:
                    opportunity = opp
                    break
            
            if not opportunity:
                return web.json_response(
                    {"success": False, "error": "Opportunity not found"},
                    status=404
                )
            
            # Execute (always paper trade from web UI for safety)
            trade_a, trade_b = await self.execution_coordinator.execute_arbitrage(
                opportunity,
                is_paper_trade=True
            )
            
            if trade_a and trade_b:
                return web.json_response({
                    "success": True,
                    "trade_a_id": trade_a.id,
                    "trade_b_id": trade_b.id,
                    "net_pnl": trade_a.net_pnl + trade_b.net_pnl
                })
            else:
                return web.json_response({
                    "success": False,
                    "error": "Execution failed"
                })
        
        except Exception as e:
            self.logger.error(f"Error executing opportunity: {e}")
            return web.json_response(
                {"success": False, "error": str(e)},
                status=500
            )
    
    async def _handle_unwind(self, request):
        """
        POST /api/unwind/{pair_id}
        
        Manually unwind a position.
        """
        try:
            pair_id = request.match_info['pair_id']
            
            # Get trades for this pair
            trades = await self.database.get_trades(pair_id=pair_id, is_settled=False)
            
            if not trades:
                return web.json_response(
                    {"success": False, "error": "No open trades for this pair"},
                    status=404
                )
            
            # Unwind
            success = await self.execution_coordinator.unwind_position(pair_id, trades)
            
            return web.json_response({
                "success": success,
                "pair_id": pair_id
            })
        
        except Exception as e:
            self.logger.error(f"Error unwinding position: {e}")
            return web.json_response(
                {"success": False, "error": str(e)},
                status=500
            )
    
    async def _handle_get_config(self, request):
        """
        GET /api/config
        
        Returns sanitized configuration (no secrets).
        """
        try:
            config = {
                "thresholds": {
                    "edge_floor": get_config("thresholds.edge_floor", 0.5),
                    "slippage_buffer": get_config("thresholds.slippage_buffer", 0.02),
                    "take_profit_threshold": get_config("thresholds.take_profit_threshold", 1.0),
                    "convergence_epsilon": get_config("thresholds.convergence_epsilon", 0.01)
                },
                "rate_limiting": {
                    "market_poll_interval": get_config("rate_limiting.market_poll_interval", 60),
                    "cool_down_per_market": get_config("rate_limiting.cool_down_per_market", 60)
                },
                "execution": {
                    "paper_trade_mode": get_config("execution.paper_trade_mode", True),
                    "max_position_size": get_config("execution.max_position_size", 100)
                },
                "matching": {
                    "similarity_threshold": get_config("matching.similarity_threshold", 0.75)
                }
            }
            
            return web.json_response(config)
        
        except Exception as e:
            self.logger.error(f"Error fetching config: {e}")
            return web.json_response(
                {"error": str(e)},
                status=500
            )
    
    def update_opportunities(self, opportunities):
        """
        Update stored opportunities (called by main loop).
        
        Args:
            opportunities: List of ArbitrageOpportunity objects
        """
        self.current_opportunities = opportunities
    
    async def start(self, host: str = None, port: int = None):
        """
        Start the web server.
        
        Args:
            host: Host to bind to (overrides config)
            port: Port to bind to (overrides config)
        """
        if host:
            self.host = host
        if port:
            self.port = port
        
        self.logger.info(f"Starting web server on {self.host}:{self.port}")
        
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        
        site = web.TCPSite(self.runner, self.host, self.port)
        await site.start()
        
        self.logger.info(f"Web server running at http://{self.host}:{self.port}")
    
    async def stop(self):
        """Stop the web server."""
        if self.runner:
            self.logger.info("Stopping web server")
            await self.runner.cleanup()
            self.runner = None

