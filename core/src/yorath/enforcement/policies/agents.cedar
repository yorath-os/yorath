// Agent constraints are forbid: the intersection "user ∩ agent ∩ data".
// The agent reaches a source only through a slot its Deployment bound to it (decision 48).
// A Record is a member of its DataAsset, so `in` covers both documents and records.

@id("asset-not-bound-to-slot")
forbid(
  principal,
  action in [Yorath::Action::"read_doc", Yorath::Action::"query_record"],
  resource
) unless { context has slot && resource in context.slot.bound };

@id("slot-class-ceiling")
forbid(
  principal,
  action in [Yorath::Action::"read_doc", Yorath::Action::"query_record"],
  resource
) when { context has slot && resource.class > context.slot.max_class };

@id("agent-tool-not-allowed")
forbid(principal, action == Yorath::Action::"use_tool", resource)
unless { context.agent.allowed_tools.contains(resource.name) };

// A tool that sends data outside is not called with a context above its ceiling.
@id("tool-class-ceiling")
forbid(principal, action == Yorath::Action::"use_tool", resource)
when { context.context_class > resource.max_class };

// A service account acts only through its own agent (decision 27).
@id("service-account-own-agent")
forbid(principal is Yorath::ServiceAccount, action, resource)
when { principal.agent != context.agent };
