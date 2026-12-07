"""Agent for pre-finalization equity report QA self-review."""

from typing import Any, List, Optional

from .base_agent import BaseAgent


class ReportReviewerAgent(BaseAgent):
    """Dedicated editor/QA agent that audits draft reports before finalization."""

    def __init__(self, llm_provider: Optional[str] = None, model: Optional[str] = None):
        """Initialize the ReportReviewerAgent."""
        super().__init__("report_reviewer", llm_provider, model)

    def _get_tools(self) -> List[Any]:
        """Self-review operates strictly on verified prompt data — no tools needed."""
        return []
