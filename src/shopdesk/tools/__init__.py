"""ShopDesk tools layer: the only way an LLM's tool requests reach the backend."""

from shopdesk.tools.definitions import (
    REGISTRY,
    GetOrderArgs,
    RequestRefundArgs,
    ToolCallStatus,
    ToolContext,
    ToolSpec,
    tool_definitions,
)
from shopdesk.tools.dispatcher import (
    ToolCallAttempt,
    ToolCallOutcome,
    ToolDispatcher,
    ToolInfrastructureError,
    ToolResult,
    ValidationIssue,
)

__all__ = [
    "REGISTRY",
    "GetOrderArgs",
    "RequestRefundArgs",
    "ToolCallAttempt",
    "ToolCallOutcome",
    "ToolCallStatus",
    "ToolContext",
    "ToolDispatcher",
    "ToolInfrastructureError",
    "ToolResult",
    "ToolSpec",
    "ValidationIssue",
    "tool_definitions",
]
