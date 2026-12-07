"""Data Collector Agent for comprehensive stock data gathering."""

from typing import Any, List, Optional

from ..config.settings import settings
from ..tools.free_data_collection import (
    FreeEconomicDataTool,
    FreeNewsTool,
    FreeSECFilingTool,
    FreeWebSearchTool,
)
from .base_agent import BaseAgent


class DataCollectorAgent(BaseAgent):
    """Agent responsible for collecting qualitative and filing context."""

    def __init__(self, llm_provider: Optional[str] = None, model: Optional[str] = None):
        """Initialize the Data Collector Agent."""
        super().__init__("data_collector", llm_provider, model)

    def _get_tools(self) -> List[Any]:
        """Get lean qualitative, filing, news, and macro tools.

        Quantitative market, financial, analyst, ownership, options, and peer
        datasets are collected deterministically by `_fetch_structured()`.
        """
        tools = []

        if settings.sec_edgar_enabled:
            tools.append(FreeSECFilingTool())

        if settings.rss_feeds_enabled:
            tools.append(FreeNewsTool())

        if settings.web_scraping_enabled:
            tools.append(FreeWebSearchTool())

        if settings.fred_enabled:
            tools.append(FreeEconomicDataTool(fred_api_key=settings.fred_api_key))

        return tools
