"""``ask_agent`` as an MCP server: rights and execution are in AgentGateway, the tool only passes
the call."""

import uuid

from mcp.server.mcpserver import Context, MCPServer

from yorath.runtime.tools.registry import EXECUTION_META, SLOT_META, ToolDeps
from yorath.runtime.tools.types import ToolResult


def build_ask_agent(deps: ToolDeps) -> MCPServer:
    server = MCPServer("yorath-ask-agent")

    @server.tool(name="ask_agent")
    async def ask_agent(agent: str, question: str, ctx: Context) -> ToolResult:
        """Pass a question to another agent of the slot, for example research-agent for an
        internet search. Call it only if the user explicitly asks to search the internet."""
        meta = ctx.request_context.meta or {}
        raw = meta.get(EXECUTION_META)
        exec_ctx = deps.contexts(uuid.UUID(str(raw))) if raw else None
        slot = exec_ctx.bindings.slot(str(meta.get(SLOT_META, ""))) if exec_ctx else None
        if exec_ctx is None or slot is None or deps.invoke_agent is None:
            return ToolResult(content="Tool called outside an Execution.", is_error=True)
        if agent not in slot.agents:
            # the policy decides only about agents bound to the slot (agent-to-agent)
            return ToolResult(
                content=f"Agent {agent} is not bound to slot {slot.name} of this agent.",
                is_error=True,
                meta={"denied": True, "code": "agent_not_bound"},
            )
        offset = int(str(meta.get("citation_offset", 0)))
        return await deps.invoke_agent(exec_ctx, agent, question, offset)

    return server
