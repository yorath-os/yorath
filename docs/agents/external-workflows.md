---
title: Workflows in Dify or your own code
description: "Keep the agent logic in Dify or a Python script and let Yorath give it the documents, the model and the helpdesk with a Deployment key: one Namespace, its bindings, every call in the journal."
---

Your agent logic can live outside Yorath: in a Dify workflow, in a Python script, in any program that speaks HTTP. Yorath then gives that workflow what it should not hold itself — the documents of a Namespace, the model, a helpdesk queue — and checks every call the same way it checks its own agents.

The workflow calls Yorath with a **Deployment key**. The key names one [Deployment](deployments.md), and through it one [Namespace](../data-access/namespaces.md), its bindings and its service account. Nothing in a request can choose another Namespace, source or connection.

## What Yorath controls, and what it does not see

| Yorath controls | Yorath does not see |
|---|---|
| every call of the key: the slot, the operation, the connection, the policies, the class of the data | what triggers the workflow, its logic and prompts |
| the model the key may call and the class of data it may receive | other data sources and connections set up in Dify or in your code |
| the journal: every call, its decision and reason, in one run | where the workflow sends an answer after Yorath returns it |

The agent card in **Agents** shows it for each agent: "Yorath controls: the model" when the revision has only a model slot, "the model and the data" when it also has data or channel slots.

## 1. Describe the agent

An agent file with `runtime: dify` (or `runtime: external` for your own code) and `triggers: [external]` declares the slots the workflow may use. The example `docs/agents/examples/contract-support.md`:

```yaml
name: contract-support
runtime: dify
mode: autonomous
hosting: external
requires:
  contracts: {kind: data, operations: [search, read], max_class: confidential}
  conversation: {kind: channel, operations: [read_thread, create_internal_note]}
  model: {kind: model, max_class: confidential}
triggers: [external]
```

Put it into `agents/custom/` (or create it in the panel) and deploy it in each Namespace with its own resources, as for any agent:

```
yorath deploy create contract-support -n alpha \
  --bind contracts=contracts --bind conversation=alpha-queue --bind model=local/alpha-chat
yorath deploy activate contract-support -n alpha
```

## 2. Decide how much leaves Yorath

A workflow outside Yorath gets whatever its key reads. So an external runtime has a **class ceiling**:

- the owner sets the ceiling of the runtime: `yorath runtime ceiling dify confidential` (`internal` until set);
- the admin of the Namespace may lower it for one Deployment: `yorath deploy external-class contract-support internal -n alpha`.

A source or a connection above the ceiling keeps the Deployment from activating (`runtime_class_too_low`). A document of a higher class inside an allowed source is withheld at the call: the answer says how many were withheld and why (`runtime_class_exceeded`), and the journal records the decision.

A connection has a class of its own, set by its admin when it is created (`--class` in `yorath connection add`): what comes through it is labelled with that class, whatever the server says.

Yorath does not see what the workflow puts into a prompt. A model call with the key is therefore checked as if it carried the highest class the Deployment can read through its slots (capped by the ceiling): a model that may not receive a contract is refused before the call, never swapped for another one.

## 3. Issue a key

In **Agents**, open the agent, then "Issue a key" in its Deployment; or:

```
yorath deploy key create contract-support -n alpha [--expires-days 90]
```

The value is shown once. A Deployment has at most two live keys: issue a second one, move the workflow to it, revoke the first (`yorath deploy key revoke contract-support <prefix> -n alpha`). Revoking and expiry act on the next call. A key works only while its Deployment is active. The card and `yorath deploy key list` show each key's prefix, expiry, last call and its source address.

A stolen key reads what the slots of its Deployment are bound to until you revoke it; it never reaches another Namespace. Keep it in the secret store of your workflow tool.

## 4. Call the operations

```
POST https://<yorath>/api/v1/slots/{slot}/{operation}
Authorization: Bearer yrd_…
X-Yorath-Run: <your run id, up to 128 characters>
Idempotency-Key: <required for write and send>
Content-Type: application/json

{ …the arguments of the operation… }
```

`GET /api/v1/slots` lists the slots of the key's Deployment with their operations, the input schema of each and whether it needs an idempotency key, so a workflow is set up without the panel.

The answer is `{"result": {...}, "data_class": "...", "execution_id": "...", "replayed": false}`. A refusal is an [RFC 9457](https://www.rfc-editor.org/rfc/rfc9457) problem (`application/problem+json`) with a `code`: `slot_not_bound`, `not_found`, `runtime_class_exceeded`, `unexpected_scope`, `idempotency_key_required`, `result_unknown` and the others of [the API reference](../reference/api.md#operations-api-for-external-workflows). The same call gives the same answer to Dify, to Python and to curl.

- **The key decides the scope.** A query parameter, the `X-Yorath-Namespace` header or a body field like `namespace`, `deployment`, `connection` or `asset` is refused with `unexpected_scope` (422) and written to the journal of the key's Namespace. A document or ticket of another Namespace answers `not_found`, the same as one that does not exist.
- **One run, one Execution.** Calls with the same `X-Yorath-Run` are steps of one Execution (trigger `external`), closed after 15 minutes without a call (`gateway.external_run_idle_seconds`). Without the header every call is an Execution of its own, and the journal falls apart into single calls; the card shows the share of such calls. In Dify use `{{#sys.workflow_run_id#}}`.
- **What the workflow claims is not trusted.** `X-Yorath-Claimed-Subject` and `X-Yorath-Claimed-Thread` are kept with the run as "claimed, not verified"; they change no right. Every call runs as the service account of the Deployment.
- **A write happens once.** An operation of kind `write` or `send` needs `Idempotency-Key`. A repeat with the same key and body gets the first answer marked `"replayed": true` and writes nothing; the same key with another body is refused. If the first call timed out, a repeat gets `409 result_unknown`: it may have been done, so nothing is written again — check the ticket by hand. Keys are remembered for 7 days.

The model is the OpenAI-compatible endpoint with the same key: `POST /v1/chat/completions` (without `model`, the first model of the Deployment's model slot) and `GET /v1/models`. Send `X-Yorath-Run` there too, so the model call is a step of the same run. In Dify, add Yorath as an "OpenAI-API-compatible" model provider with the base URL `https://<yorath>/v1` and the key.

Three things to know about Dify:

- **One key per model name in a workspace.** Dify keeps one credential for a model of a provider, so two apps of one workspace that use `local/default` call it with the same Deployment key. Give each Namespace its own Dify workspace, or call `/v1/chat/completions` from an HTTP Request node with the key of the app.
- **The model node sends no `X-Yorath-Run`.** A call from Dify's model node is a run of its own in the journal. To keep the model call inside the run, use an HTTP Request node for it.
- **Yorath on a private address.** Dify blocks requests to private addresses. When Yorath and Dify share a host or a private network, allow the address in Dify (`SSRF_PROXY_ALLOW_PRIVATE_DOMAINS` or `SSRF_PROXY_ALLOW_PRIVATE_IPS` of its `ssrf_proxy` service).

A Deployment key opens nothing else: not the panel, not the journal, not another agent.

When the Namespace has its [gateway](runtime-behind-gateway.md) on, the key works only through that gateway: the workflow calls `http://yorath.<namespace>.yorath.internal` from the network of the Namespace, and a direct call is refused with `gateway_required`.

## The examples

- `docs/agents/examples/contract-support.md` — the agent file.
- `docs/agents/examples/contract_support_client.py` — the workflow in about forty lines of Python: read the ticket, search the contracts, ask the model, save an internal note. `YORATH_URL=https://<yorath> YORATH_KEY=yrd_… python contract_support_client.py <ticket id> <run id>`.
- `docs/agents/examples/contract-support.dify.yml` — the same workflow as a Dify DSL file. It imports and runs in Dify 1.20.0. Set the app's environment variables `YORATH_URL` and `YORATH_KEY` (secret) after importing it.

## Zammad

The distribution ships a Zammad connector: an MCP server with two operations, `read_thread` (read) and `create_internal_note` (write). There is no operation that answers the customer or opens a ticket: the workflow can only leave drafts for an operator.

1. Start it: `docker compose --profile zammad up -d connector-zammad` in the installation directory.
2. Connect it as a tool and confirm its operations:

   ```
   yorath tool add zammad http://connector-zammad:8080/mcp --requires-connection \
     --config-schema /app/connectors/zammad/config-schema.json
   yorath tool confirm zammad read_thread --effect read
   yorath tool confirm zammad create_internal_note --effect write
   ```
3. In each Namespace, a connection to one queue (a Zammad group) with a Zammad API token:

   ```
   printf '%s' "$ZAMMAD_TOKEN" | yorath connection add alpha-queue --provider zammad -n alpha \
     --config '{"url": "https://zammad.example", "group": "Alpha"}' \
     --allow read_thread,create_internal_note --class confidential --secret-stdin
   ```

The connector checks every ticket against the queue of its connection: a ticket of another queue answers `not_found`, even when the token could read it. The note is an article of type `note` with `internal: true` in the same ticket: operators see it, the customer gets nothing. The connector reaches Zammad through the egress proxy of the node; add the Zammad host to the allowed domains.

## In the journal

Open the run in **Journal**: its run id, the Agent Revision, the Deployment, the service account, the key's prefix, the source address and the claimed context, then every step — the slot and operation, the source and documents or the connection and the note id, the model, the decision with its reason, the class, whether the answer was a replay, and a write whose result is unknown. Keys, tokens and connection secrets are never shown. The admin of a Namespace sees only its own runs.

## Limits

- Yorath does not start the workflow: its triggers stay in Dify or your code (receiving events and starting a workflow is planned later).
- A run cannot be bound to one ticket: the key opens every ticket of its queue.
- An unknown write result is not reconciled with Zammad automatically yet.
- The source address is the address the core sees; behind the entry proxy it may be the proxy's.
