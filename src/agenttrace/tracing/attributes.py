"""Attribute names following the OpenTelemetry GenAI semantic conventions.

Only names that the architecture already plans to record are defined here; instrumentation
that sets them arrives with the LLM client (M1.4) and tools (M1.3/M1.5). Using the OTel names
keeps an OTel exporter possible later without renaming anything. We do not use the OTel SDK.

Note: the GenAI conventions are still at OpenTelemetry's "Development" stability level and
may change; if they do, update the strings here in one place.

Span-name convention (not enforced): "chat {model}" for LLM calls and
"execute_tool {tool_name}" for tool calls, as in the GenAI conventions.
"""

GEN_AI_OPERATION_NAME = "gen_ai.operation.name"
GEN_AI_PROVIDER_NAME = "gen_ai.provider.name"
GEN_AI_REQUEST_MODEL = "gen_ai.request.model"
GEN_AI_REQUEST_MAX_TOKENS = "gen_ai.request.max_tokens"
GEN_AI_RESPONSE_MODEL = "gen_ai.response.model"
GEN_AI_RESPONSE_ID = "gen_ai.response.id"
GEN_AI_RESPONSE_FINISH_REASONS = "gen_ai.response.finish_reasons"
GEN_AI_USAGE_INPUT_TOKENS = "gen_ai.usage.input_tokens"
GEN_AI_USAGE_OUTPUT_TOKENS = "gen_ai.usage.output_tokens"
GEN_AI_TOOL_NAME = "gen_ai.tool.name"
GEN_AI_TOOL_CALL_ID = "gen_ai.tool.call.id"

# General OpenTelemetry attribute: host of the endpoint the client talked to (a test mock host
# makes test traces visibly distinct from real provider evidence).
SERVER_ADDRESS = "server.address"
