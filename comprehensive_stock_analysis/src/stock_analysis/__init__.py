"""
EquityLens

Local-first multi-agent equity and ETF research platform: a CrewAI analysis
pipeline, a Parquet + DuckDB quantitative sidecar, and a FastAPI web workspace.
"""

__version__ = "0.1.0"
__author__ = "EquityLens contributors"
__license__ = "MIT"

__all__ = [
    "Settings",
    "StockAnalysisFlow",
]


def __getattr__(name: str):
    if name == "Settings":
        from .config.settings import Settings

        return Settings
    if name == "StockAnalysisFlow":
        from .crew.flow_crew import StockAnalysisFlow

        return StockAnalysisFlow
    raise AttributeError(f"module 'stock_analysis' has no attribute {name!r}")
