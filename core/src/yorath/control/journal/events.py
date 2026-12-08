"""§8 event types and OTel GenAI semantic conventions attribute keys."""

from enum import StrEnum
from typing import Any


class AuditEventType(StrEnum):
    EXECUTION_STARTED = "execution.started"
    EXECUTION_FINISHED = "execution.finished"
    TOOL_CALLED = "tool.called"
    DATA_ACCESSED = "data.accessed"
    POLICY_DENIED = "policy.denied"
    AGENT_INVOKED = "agent.invoked"
    LLM_CALLED = "llm.called"
    SECRET_ISSUED = "secret.issued"
    SECRET_REVOKED = "secret.revoked"
    EGRESS_ALLOWED = "egress.allowed"
    EGRESS_BLOCKED = "egress.blocked"
    SANDBOX_STARTED = "sandbox.started"
    SANDBOX_STOPPED = "sandbox.stopped"
    OUTCOME_RECORDED = "outcome.recorded"
    AUTH_LOGIN = "auth.login"
    AUTH_LOGIN_FAILED = "auth.login_failed"
    AUTH_LOGOUT = "auth.logout"
    USER_CREATED = "user.created"
    USER_UPDATED = "user.updated"
    DOCUMENT_UPLOADED = "document.uploaded"
    DOCUMENT_DELETED = "document.deleted"
    AGENT_UPDATED = "agent.updated"
    AGENT_CREATED = "agent.created"
    INSTALLATION_RESTORED = "installation.restored"
    MODEL_REGISTERED = "model.registered"
    EGRESS_UNPROTECTED = "egress.unprotected"  # node network bypassed Yorath (change node-egress)
    EGRESS_RESTORED = "egress.restored"
    # connected agents (change connected-agents)
    AGENT_CONNECTED = "agent.connected"
    AGENT_DISCONNECTED = "agent.disconnected"
    AGENT_REMOVED = "agent.removed"
    AGENT_CHANNEL_CHANGED = "agent.channel_changed"
    AGENT_NETWORK_CHANGED = "agent.network_changed"
    AGENT_VERSION_CHANGED = "agent.version_changed"
    # cluster (change cluster-nodes)
    NODE_JOINED = "node.joined"
    NODE_APPROVED = "node.approved"
    NODE_REVOKED = "node.revoked"
    NODE_LOST = "node.lost"
    NODE_BACK = "node.back"
    NODE_OVER_LIMIT = "node.over_limit"  # a node reported more than its limits allow (S6)
    # model catalog and placements (change model-placements)
    MODEL_PLACED = "model.placed"
    MODEL_REMOVED = "model.removed"
    MODEL_MOVED = "model.moved"  # to a server with another window (pre-public-hardening R2)
    NODE_CLASSES_CHANGED = "node.classes_changed"
    # change field-fixes-0-7
    API_KEY_MODELS_CHANGED = "api_key.models_changed"
    AGENT_MODEL_CHANGED = "agent.model_changed"
    AGENT_RESTARTED = "agent.restarted"
    MODEL_DEFAULT_SWITCHED = "model.default_switched"
    # change namespaces
    NAMESPACE_CREATED = "namespace.created"
    NAMESPACE_UPDATED = "namespace.updated"
    NAMESPACE_MEMBER_ADDED = "namespace.member_added"
    NAMESPACE_MEMBER_REMOVED = "namespace.member_removed"
    NAMESPACE_DENIED = "namespace.denied"
    GRANT_CREATED = "grant.created"
    GRANT_REVOKED = "grant.revoked"
    # change agent-slots-and-bindings
    DEPLOYMENT_CREATED = "deployment.created"
    DEPLOYMENT_UPDATED = "deployment.updated"
    DEPLOYMENT_ACTIVATED = "deployment.activated"
    DEPLOYMENT_DEGRADED = "deployment.degraded"
    DEPLOYMENT_DISABLED = "deployment.disabled"
    AGENT_MIGRATED = "agent.migrated"
    EXECUTION_REJECTED = "execution.rejected"  # refused before an Execution exists
    # change tool-providers-and-connections
    TOOL_PROVIDER_REGISTERED = "tool_provider.registered"
    TOOL_PROVIDER_REFRESHED = "tool_provider.refreshed"
    TOOL_PROVIDER_DISABLED = "tool_provider.disabled"
    TOOL_PROVIDER_ENABLED = "tool_provider.enabled"
    TOOL_PROVIDER_REMOVED = "tool_provider.removed"
    OPERATION_CONFIRMED = "operation.confirmed"
    OPERATION_DISABLED = "operation.disabled"
    OPERATION_ENABLED = "operation.enabled"
    OPERATION_CONTRACT_UPDATED = "operation.contract_updated"  # a compatible change, accepted
    OPERATION_CONTRACT_CHANGED = "operation.contract_changed"  # waits for the owner
    CONNECTION_CREATED = "connection.created"
    CONNECTION_UPDATED = "connection.updated"
    CONNECTION_DISABLED = "connection.disabled"
    CONNECTION_ENABLED = "connection.enabled"
    # change deployment-api-and-helpdesk-slice
    DEPLOYMENT_KEY_CREATED = "deployment.key_created"
    DEPLOYMENT_KEY_REVOKED = "deployment.key_revoked"
    REQUEST_UNEXPECTED_SCOPE = "request.unexpected_scope"  # a call tried to pick its own scope
    TOOL_REPLAYED = "tool.replayed"  # a repeat with the same Idempotency-Key got the first answer
    RUNTIME_UPDATED = "runtime.updated"  # the owner changed the class ceiling of a runtime
    # change namespace-egress-gateway (decision 51); ``egress.allowed`` and ``egress.blocked`` of a
    # Namespace gateway are told from the node proxy ones by ``details.source = "namespace"``
    EGRESS_LEARNED = "egress.learned"  # mode learn let a new address through
    EGRESS_FAILED = "egress.failed"  # the real system of a resource did not answer
    EGRESS_RESOURCE_CREATED = "egress.resource_created"
    EGRESS_RESOURCE_UPDATED = "egress.resource_updated"
    EGRESS_RESOURCE_DISABLED = "egress.resource_disabled"
    EGRESS_RESOURCE_ENABLED = "egress.resource_enabled"
    EGRESS_RESOURCE_DELETED = "egress.resource_deleted"
    EGRESS_MODE_CHANGED = "egress.mode_changed"
    EGRESS_TOKEN_ROTATED = "egress.token_rotated"
    EGRESS_REQUEST_APPROVED = "egress.request_approved"
    EGRESS_REQUEST_DISMISSED = "egress.request_dismissed"
    EGRESS_GATEWAY_DENIED = "egress.gateway_denied"  # a gateway key asked for what is not its own


class Decision(StrEnum):
    PERMIT = "permit"
    DENY = "deny"


class ControlLevel(StrEnum):
    TOOL = "tool"
    SANDBOX = "sandbox"
    GATEWAY = "gateway"  # an agent outside Yorath: only model calls are under control


class GenAI:
    """OTel GenAI attribute keys (opentelemetry.io/docs/specs/semconv/gen-ai/)."""

    OPERATION_NAME = "gen_ai.operation.name"
    PROVIDER_NAME = "gen_ai.provider.name"
    REQUEST_MODEL = "gen_ai.request.model"
    RESPONSE_MODEL = "gen_ai.response.model"
    INPUT_TOKENS = "gen_ai.usage.input_tokens"
    OUTPUT_TOKENS = "gen_ai.usage.output_tokens"
    TOOL_NAME = "gen_ai.tool.name"
    AGENT_NAME = "gen_ai.agent.name"
    CONVERSATION_ID = "gen_ai.conversation.id"
    INPUT_MESSAGES = "gen_ai.input.messages"
    OUTPUT_MESSAGES = "gen_ai.output.messages"


def llm_attributes(
    *,
    provider: str,
    request_model: str,
    response_model: str | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    input_messages: list[dict[str, Any]] | None = None,
    output_messages: list[dict[str, Any]] | None = None,
    operation: str = "chat",
) -> dict[str, Any]:
    """``llm.called`` span attributes: prompt and answer live only here, never in the audit log."""
    attrs: dict[str, Any] = {
        GenAI.OPERATION_NAME: operation,
        GenAI.PROVIDER_NAME: provider,
        GenAI.REQUEST_MODEL: request_model,
    }
    if response_model is not None:
        attrs[GenAI.RESPONSE_MODEL] = response_model
    if input_tokens is not None:
        attrs[GenAI.INPUT_TOKENS] = input_tokens
    if output_tokens is not None:
        attrs[GenAI.OUTPUT_TOKENS] = output_tokens
    if input_messages is not None:
        attrs[GenAI.INPUT_MESSAGES] = input_messages
    if output_messages is not None:
        attrs[GenAI.OUTPUT_MESSAGES] = output_messages
    return attrs


def tool_attributes(name: str, **extra: Any) -> dict[str, Any]:
    return {GenAI.OPERATION_NAME: "execute_tool", GenAI.TOOL_NAME: name, **extra}


def agent_attributes(name: str, **extra: Any) -> dict[str, Any]:
    return {GenAI.OPERATION_NAME: "invoke_agent", GenAI.AGENT_NAME: name, **extra}
