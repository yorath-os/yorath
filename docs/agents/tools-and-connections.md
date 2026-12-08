---
title: Tools and connections
description: "Connect an MCP server as a tool, confirm its operations, and give an agent one mailbox or queue through a connection with only the operations it may use."
---

A **tool** is an MCP server. Yorath has a built-in one, `yorath`, with the operations `search_docs`, `read_doc`, `query_records`, `web_search`, `ask_agent` and `github`; the owner can connect any other MCP server that speaks Streamable HTTP. Each tool of the server is an **operation**: `<tool>.<operation>` (`helpdesk.read_thread`), with the schemas from the server's `tools/list`, a kind of effect — `read`, `write` or `send` (a message to a person) — and a contract version.

A **connection** is one configured mailbox, queue or account of a tool in a [Namespace](../data-access/namespaces.md): its settings, its secret and the operations it allows. An agent reaches a connection only through a slot of its [Deployment](deployments.md) and never sees the secret.

Connecting a tool gives no agent anything. An agent gets an operation only when an admin binds it to a slot of the agent's Deployment, and every call still goes through the Gateway: the slot, the operation, the connection and the policies are checked before the server is called.

## Connect an MCP server

Only the owner connects, refreshes and disables tools.

```
yorath tool add helpdesk https://helpdesk.example/mcp --requires-connection
yorath tool list
```

Or in the panel: Tools → "Connect an MCP server". Yorath reads `tools/list` and shows every operation with its description and the effect the server suggests. An external server is someone else's code: its description is text the model will read and may carry instructions. Every new operation stays **off** until you have read it and confirmed it with the effect you choose:

```
yorath tool confirm helpdesk read_thread --effect read
yorath tool confirm helpdesk create_internal_note --effect write
```

`--requires-connection` says every call needs a connection of the Namespace (the server serves several mailboxes or queues). `--config-schema <file>` gives the JSON Schema of a connection's settings; a connection that does not fit it is refused.

It worked if `yorath tool list` shows the operations `confirmed`.

## When the server changes

Yorath compares the operations with the server every `gateway.tool_refresh_seconds` (one hour) and on `yorath tool refresh <tool>` (Tools → "Refresh"):

- a new optional input field or a new result field is accepted, with `operation.contract_updated` in the journal;
- a removed or newly required input field, a changed type, a removed result field, or a **new description** puts the operation into `contract_changed`: its calls are refused, the Deployments with it become `degraded`, and the journal shows `operation.contract_changed` with the old and the new version. Read the change and confirm again to put them back;
- an operation the server no longer lists is `removed`.

A server that does not answer keeps its operations as they were; a call to it ends with a tool error, and the Deployment does not degrade.

## Turn a tool or an operation off

```
yorath tool disable helpdesk create_internal_note
yorath tool disable helpdesk
```

The next call is refused with `operation_disabled` in every Namespace, before anything reaches the server, and the Deployments that use it become `degraded`. `yorath tool enable …` brings them back without any other change. A tool that a slot or a connection uses is not removed; disable it instead.

## Create a connection

An admin of the Namespace creates connections (Connections → "New connection"):

```
printf '%s' "$HELPDESK_TOKEN" | yorath connection add support-queue --provider helpdesk -n support --class confidential \
  --config '{"queue": "support"}' --allow read_thread --secret-stdin
yorath connection list -n support
```

`--class` (required) is the [data class](../data-access/data-classes.md) of what the connection's operations return: a ticket thread of a support queue is usually `confidential`. The admin sets it, not the server: every result through the connection carries that class, so a later model call is checked against it, and an [external workflow](external-workflows.md) above its ceiling does not get it.

The settings are not secret and are shown; the secret goes to the built-in secret store and is never shown again — the panel and the API say only "secret set". Only the ticked operations are allowed; an empty list allows none. An operation the tool does not have is refused.

The tool's server gets the connection with each call as headers of the MCP request: `Authorization: Bearer <secret>`, `X-Yorath-Connection: <name>` and `X-Yorath-Connection-Config: <settings as base64 JSON>`. A `write` or `send` call of an external workflow also carries its idempotency key in the request `_meta` as `yorath/idempotency-key`, so a server can keep it next to what it wrote. Neither the model nor the agent passes a connection or a secret as an argument: the slot binding decides which connection a call uses. If a server echoes the secret back, the model, the trace and the journal get `[redacted]` in its place.

Disabling a connection (`yorath connection disable support-queue -n support`) refuses the next call through it with `connection_disabled`, in its own Namespace only.

## Give it to an agent

A `channel` slot is bound to exactly one connection; a `tool` slot to operations of the catalog, plus a connection when their tool needs one:

```markdown
requires:
  conversation: {kind: channel, operations: [read_thread, create_internal_note]}
  notes: {kind: tool, operations: [create_note], optional: true}
```

```
yorath deploy create desk-agent -n support --bind conversation=support-queue \
  --bind notes=notes.create_note --bind model=local/default
yorath deploy activate desk-agent -n support
```

The activation check compares the slot with the connection: a connection that allows only `read_thread` to a slot that also needs `create_internal_note` gives `operation_not_allowed` with the slot and the operation, and the Deployment stays `draft`. A connection of another Namespace is not found by name; bound by its id it gives `resource_not_in_namespace`, without its name or settings.

The agent is offered `helpdesk__read_thread` and `helpdesk__create_internal_note` with the server's schemas (built-in operations keep their short names). Each call is in the journal as `tool.called` with the operation, the connection and the kind of effect — never the secret or the authorization header.

## Not yet

OAuth sign-in of an MCP server, servers started over stdio, a catalog of third-party servers, and operations of kind `send` that wait for a person's approval are not part of this release.
