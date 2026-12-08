---
title: API
description: "The OpenAI-compatible /v1 endpoint: keys, supported calls, what the journal records, context window."
---

Yorath serves its local model to any client compatible with OpenAI Chat Completions: the `openai`
Python SDK, Continue, Open WebUI, curl. Ollama is never exposed — every call goes through the Gateway.

## Connect a client

1. In the web panel, open API keys and create a key. It is shown once; the database stores only its
   hash.
2. Use `https://<panel address>/v1` as the base URL. Set `model` to a name allowed by the key,
   such as `local/default` or `openrouter/default`. `GET /v1/models` lists the names available to
   that key. The request example in the panel uses an allowed model.

A key belongs to the [Namespace](../data-access/namespaces.md) selected when it was created: its
calls run there, and `GET /v1/models` lists only the models granted to that Namespace.

For `openrouter/default`, the owner can choose the provider model in **System → Configuration**
under **OpenRouter model**. Enter a catalog ID such as `openai/gpt-5.5`. Clients keep calling
`openrouter/default` after a model change and can continue using their existing API keys.

```sh
curl https://<address>/v1/chat/completions \
  -H "Authorization: Bearer yorath_key_…" \
  -H "Content-Type: application/json" \
  -d '{"model": "local/default", "messages": [{"role": "user", "content": "Hello"}]}'
```

```python
from openai import OpenAI

client = OpenAI(base_url="https://<address>/v1", api_key="yorath_key_…")
for chunk in client.chat.completions.create(
    model="local/default", stream=True, messages=[{"role": "user", "content": "Hello"}]
):
    print(chunk.choices[0].delta.content or "", end="")
```

Supported: `GET /v1/models`, `POST /v1/chat/completions` and `POST /v1/responses` (the Responses
API, needed by Codex), streaming or not, including `tools` of type `function`: the client runs the
tools itself, and Yorath sees only their names. Both formats produce the same `model-api` execution
with the same checks and a journal without text.


An agent answers on the same endpoint with a key narrowed to it: [curl and Telegram](../agents/curl-and-telegram.md#agent-over-an-api-key).

## Your API key and how to keep it safe

A key is created on the API keys screen and shown once. It gives access to the Yorath model on your
behalf.

- Don't paste the key into chats, emails or shared files. If it ended up in a conversation, revoke it on
  the same screen and create a new one.
- Keep the key in an environment variable (`export YORATH_API_KEY=...`), not in a config file.
- Use a model key for the model API. To talk to an agent, use an agent key or sign in to the panel.
  See [curl and Telegram](../agents/curl-and-telegram.md#message-your-agent-from-the-terminal).

## What the journal shows

Every request is an execution of the built-in `model-api` agent (`hosting: external`, control level
`gateway`) on behalf of the key owner. The journal records the model, tokens, time, result and denials.
The request and response text appears in neither the trace nor the audit.

**Which models a key may call.** A key calls "All models" (every chat model of the catalog; the
external `openrouter/default` too, once OpenRouter is connected with your consent) or only the models
ticked for it. Choose it when you create the key and change it on the API keys screen with "Change":
the key stays the same. A model outside the key's set gets 403 `model_not_allowed`, the provider isn't
called, and the denial is visible in the journal. Data classes still apply: a Confidential context
never goes to an external model. Keys created before 0.8.0 keep the local models only.

A revoked key and the key of a disabled user get 401. The owner sees and can revoke every user's keys.

## Context window

Each model has its own window (`context_length`, shown on the Models screen): 32,768 on a node with a
GPU, 4,096 on CPU. Clients with long requests (Codex, IDE agents) get a truncated context with the CPU
window.

## Deployments

An admin of a Namespace manages the Deployments of its agents with a session of the panel and the
header `X-Yorath-Namespace` (see [Deployments](../agents/deployments.md)):

| Call | What it does |
|---|---|
| `GET /api/deployments` | the Deployments of the Namespace with status, bindings and check problems |
| `POST /api/deployments` `{"agent", "bindings": {"<slot>": ["<ref>", …]}, "revision_policy"}` | a `draft`; a source by its name, a granted one by its id, a model or agent by name, an operation as `<tool>.<operation>`, a connection by its name or id |
| `PUT /api/deployments/{id}/bindings` `{"bindings": {…}}` | replaces the bindings of the named slots; an empty list unbinds one |
| `POST /api/deployments/{id}/check` | the activation check: `{"problems": [{"slot", "code", "detail", "operation"?}]}` |
| `POST /api/deployments/{id}/activate` | `active`, or `422` with the problems |
| `POST /api/deployments/{id}/disable`, `PATCH /api/deployments/{id}` `{"revision_policy", "revision_no"}` | turn it off; follow the latest revision or pin one |

| `PUT /api/deployments/{id}/external-class` `{"data_class"}` | an agent on `dify` or `external`: the highest class its runtime may receive, not above the owner's ceiling (`422 above_runtime_ceiling`) |
| `GET /api/deployments/{id}/keys`, `POST /api/deployments/{id}/keys` `{"expires_at"?}`, `DELETE /api/deployments/{id}/keys/{key_id}` | Deployment keys: the value only in the answer to `POST`; at most two live (`409 too_many_keys`) |
| `GET /api/runtime-types`, `PUT /api/runtime-types/{name}` `{"max_data_class"}` | the runtimes; the owner sets the ceiling of `dify` and `external` |

A Deployment of another Namespace answers `404 deployment_not_found`, like one that does not exist.

## Operations API for external workflows

A workflow outside Yorath calls the slots of one Deployment with its key (see [Workflows in Dify or your own code](../agents/external-workflows.md)): `Authorization: Bearer yrd_…`, optional `X-Yorath-Run`, `Idempotency-Key` for `write` and `send`.

| Call | What it does |
|---|---|
| `GET /api/v1/slots` | the slots of the key's Deployment: operations with `url`, `effect`, `idempotency_key` (`required` or `not_used`) and `input_schema`; the models of the model slot |
| `POST /api/v1/slots/{slot}/{operation}` `{…arguments…}` | the operation through the Gateway: `{"result": {"content", "citations"?, "structured"?, "withheld"?}, "data_class", "execution_id", "replayed"}` |
| `GET /v1/models`, `POST /v1/chat/completions` | the model with the same key: the models of the model slot, a step of the run of `X-Yorath-Run` |

A refusal is `application/problem+json` (RFC 9457) with `code`:

| Status | `code` | When |
|---|---|---|
| 401 | `invalid_deployment_key` | no key, a revoked or expired one |
| 403 | `deployment_not_active`, `agent_disabled` | the Deployment is not active |
| 403 | `slot_not_bound`, `operation_not_in_slot`, `operation_disabled`, `contract_changed`, `connection_disabled`, `operation_not_allowed`, `connection_required`, `policy_denied` | the same checks as the agent loop |
| 403 | `runtime_class_exceeded` | the document or the connection is above the class ceiling of the runtime |
| 404 | `not_found` | a document or ticket of another Namespace or queue, or one that does not exist |
| 400 | `idempotency_key_required`, `bad_run_id` | a write without `Idempotency-Key`; `X-Yorath-Run` over 128 characters |
| 422 | `unexpected_scope` | a query parameter, `X-Yorath-Namespace` or a body field naming a Namespace, Deployment, connection or source |
| 422 | `invalid_arguments`, `idempotency_key_reused` | arguments outside the schema; the key was used with another body |
| 409 | `result_unknown`, `idempotency_in_progress` | the first call with the key timed out, or is still running |
| 502, 504 | `tool_error`, `tool_unreachable`, `tool_timeout` | the tool's server failed |

A Deployment key opens no other route.

## Tools and connections

The tool catalog is the owner's; an admin of a Namespace reads it (see [Tools and connections](../agents/tools-and-connections.md)):

| Call | What it does |
|---|---|
| `GET /api/tools` | tools with their operations: `ref`, `effect`, schemas, `contract_version`, `state`. An admin sees the built-in operations and the confirmed ones |
| `POST /api/tools/providers` `{"name", "url", "requires_connection", "config_schema"}` | owner: register an MCP server (Streamable HTTP); its operations wait for confirmation |
| `POST /api/tools/providers/{id}/refresh` | owner: compare with `tools/list` of the server now: `{"added", "updated", "changed", "removed"}` |
| `PUT /api/tools/providers/{id}/enabled`, `PUT /api/tools/operations/{id}/enabled` `{"enabled"}` | owner: stop or allow the next call in every Namespace |
| `POST /api/tools/operations/{id}/confirm` `{"effect": "read\|write\|send"}` | owner: accept the description, the schemas and the kind of effect as shown |
| `DELETE /api/tools/providers/{id}` | owner: remove a tool nothing is bound to (`409 provider_in_use` otherwise) |
| `GET /api/connections`, `GET /api/connections/{id}` | the connections of the Namespace: settings, `secret_set`, `allowed_operations`; never the secret |
| `POST /api/connections` `{"name", "provider", "config", "secret", "allowed_operations", "data_class"}` | admin: a connection; `data_class` is the class of what its operations return; an operation the tool lacks is `422 operation_not_supported` |
| `PATCH /api/connections/{id}` `{"config"?, "secret"?, "allowed_operations"?, "data_class"?}`, `PUT /api/connections/{id}/enabled` | admin: change it or turn it off for the next call in this Namespace |

Anyone but the owner gets `403` on a change of the catalog; a connection of another Namespace answers `404 connection_not_found`.

