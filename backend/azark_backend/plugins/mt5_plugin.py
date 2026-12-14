import logging
import json
try:
    import MetaTrader5 as mt5
except (ImportError, ModuleNotFoundError):
    mt5 = None
from plugins.base import BasePlugin

logger = logging.getLogger("AZARK.Plugins.MT5")

class MT5Plugin(BasePlugin):
    """
    Financial Engineering Core: Connects AZARK OS directly to the MetaTrader 5 terminal.
    Provides live market data and trade execution capabilities to the TradingAgent.
    """
    
    def __init__(self):
        self.name = "MetaTrader5"
        self.event_bus = None

    def initialize(self, event_bus) -> None:
        self.event_bus = event_bus
        # Attempt to initialize the connection to the MT5 terminal
        if not mt5.initialize():
            logger.error(f"MT5 Initialization failed. Make sure MetaTrader 5 is installed and open. Error: {mt5.last_error()}")
        else:
            logger.info("MetaTrader 5 connection established successfully.")

    def get_tool_schemas(self):
        """Exposes the MT5 capabilities to the AI Agent."""
        return [
            {
                "type": "function",
                "function": {
                    "name": "get_account_info",
                    "description": "Retrieves the current MetaTrader 5 account information including balance, equity, and leverage. Use this to check risk parameters.",
                    "parameters": {
                        "type": "object",
                        "properties": {},
                        "required": []
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "get_live_price",
                    "description": "Gets the current Bid and Ask price for a specific trading symbol (e.g., EURUSD, XAUUSD).",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "symbol": {
                                "type": "string", 
                                "description": "The exact trading symbol name, e.g., 'EURUSD' or 'BTCUSD'"
                            }
                        },
                        "required": ["symbol"]
                    }
                }
            }
        ]

    def execute_tool(self, tool_name: str, kwargs: dict) -> str:
        """Routes the LLM's request to the correct MT5 API function."""
        if tool_name == "get_account_info":
            return self._get_account_info()
        elif tool_name == "get_live_price":
            return self._get_live_price(kwargs.get("symbol"))
        return f"System Error: Tool '{tool_name}' not recognized in MT5Plugin."

    def _get_account_info(self) -> str:
        account_info = mt5.account_info()
        if account_info is None:
            return f"Failed to retrieve account info. Error: {mt5.last_error()}"
        
        info_dict = account_info._asdict()
        return json.dumps({
            "login_id": info_dict.get("login"),
            "balance": info_dict.get("balance"),
            "equity": info_dict.get("equity"),
            "margin_free": info_dict.get("margin_free"),
            "leverage": info_dict.get("leverage")
        })

    def _get_live_price(self, symbol: str) -> str:
        # Ensure the symbol is active in the Market Watch
        mt5.symbol_select(symbol, True)
        tick = mt5.symbol_info_tick(symbol)
        
        if tick is None:
            return f"Failed to get price for {symbol}. Make sure the symbol exists in your broker. Error: {mt5.last_error()}"
        
        return json.dumps({
            "symbol": symbol,
            "bid_price": tick.bid,
            "ask_price": tick.ask
        })
