"""ShopDesk tools layer: the only way an LLM's tool requests reach the backend."""

from shopdesk.tools.definitions import (
    RAG_REGISTRY,
    REGISTRY,
    GetOrderArgs,
    RequestRefundArgs,
    SearchPoliciesArgs,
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
    "RAG_REGISTRY",
    "REGISTRY",
    "GetOrderArgs",
    "RequestRefundArgs",
    "SearchPoliciesArgs",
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
