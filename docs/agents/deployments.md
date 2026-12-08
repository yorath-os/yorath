---
title: Deployments and bindings
description: "Put one agent revision into a Namespace, bind its slots to that Namespace's sources and models, and see what is missing before the first run."
---

An agent file says what the agent needs — its slots (see [Agent file format](../reference/agent-file-format.md)). A **Deployment** puts the agent into one [Namespace](../data-access/namespaces.md) and binds each slot to resources of that Namespace: its own sources, sources granted to it, models granted to it, agents deployed there, operations of the [tool catalog](tools-and-connections.md) and its own connections. The same revision can run in `alpha` with the contracts of `alpha` and in `beta` with the contracts of `beta`; changing the bindings of one Deployment never changes the other.

The bindings, not the file, decide what a run may reach: a source that is not bound to a slot is not searched, a model that is not bound is refused with `model_not_allowed`, an unbound slot gives the agent no tool. The policies still decide on top of that what each user may see.

## Status

| Status | Meaning |
|---|---|
| `draft` | created, the activation check has not passed yet; the agent is not in Chat |
| `active` | the check passed; the agent runs in the Namespace |
| `degraded` | a recheck found a problem (a grant revoked, a source disabled or above the slot ceiling, a new revision with an unbound slot, an operation or a connection disabled, a tool whose contract changed); a new run is refused as a `config_error` Execution with the problem codes, until the cause is fixed — then it is `active` again by itself |
| `disabled` | turned off by an admin of the Namespace |

A Namespace that the owner disables runs nothing: a run is refused before any policy, and the journal of that Namespace shows `execution.rejected` with `namespace_disabled`.

## The activation check

Activation runs the check; a Deployment with problems stays `draft` and the answer lists every problem with its slot:

| Code | What is wrong |
|---|---|
| `slot_unbound` | a slot that is not optional has nothing bound |
| `resource_not_in_namespace` | the bound resource is neither in this Namespace nor granted to it (a source of another Namespace is not named) |
| `operation_not_granted` | the grant of the source lacks an operation of the slot, or was revoked |
| `operation_not_supported` | the source cannot do an operation of the slot (a table cannot be searched, documents cannot be queried) |
| `class_above_slot` | the source's class is above the slot's `max_class` |
| `model_class_too_low` | the default model does not allow the highest class of the slots |
| `resource_disabled` | the bound source or model is disabled |
| `unknown_slot` | a binding of a slot the current revision does not declare |
| `operation_disabled` | a bound operation or its tool is disabled by the owner, waits for the owner's confirmation, or the server no longer lists it |
| `contract_changed` | the tool changed the schema or the description of a bound operation; the owner has to confirm the new version |
| `operation_not_allowed` | the bound connection does not allow an operation the slot needs |
| `operation_not_in_slot` | a tool slot binds an operation its revision does not declare |
| `connection_disabled` | the bound connection is disabled |
| `connection_required` | the tool of a bound operation needs a connection, and the slot has none |

A problem of a tool or channel slot also names the operation: `{slot: conversation, code: operation_not_allowed, operation: create_internal_note}`. A connection of another Namespace is not named: bound by its id, it gives `resource_not_in_namespace` and nothing else.

A grant never raises a ceiling: a confidential source granted to a Namespace does not fit a slot with `max_class: internal`. Additional models of a binding are not checked against the class: a call to one of them with data above its classes is blocked at the call, without switching to another model.

## In the panel

Agents → pick an agent. The card shows the Deployment of the selected Namespace: status, revision, each slot with what it is bound to and its ceiling, and the problems of the check. "Change bindings" (or "Deploy here" for an agent without a Deployment in this Namespace) opens the bindings: tick the sources, models, agents, operations or connections for each slot and click "Save and check". The check report shows each problem; an empty report activates the Deployment. Only an admin of the Namespace (and the owner) sees the Agents section.

## From the server

```
yorath deploy create <agent> -n <namespace> --bind docs=contracts --bind model=local/default
yorath deploy check <agent> -n <namespace>
yorath deploy activate <agent> -n <namespace>
yorath deploy bind <agent> -n <namespace> --bind docs=contracts,shared/regulations
yorath deploy disable <agent> -n <namespace>
yorath deploy list [-n <namespace>]
```

A source of the Namespace is named by its name, a source granted from another Namespace as `<namespace>/<source>`; models and agents by name, an operation as `<tool>.<operation>` (`yorath.web_search`), a connection by its name in the Namespace (`--bind conversation=support-queue`). Through the API, `POST /api/deployments` takes the same bindings with a granted source by its id.

It worked if `yorath deploy list` shows the Deployment `active` and the agent answers in Chat of that Namespace.

## Revisions

A Deployment with `revision_policy: latest` (the default) moves to a new revision of the agent file and is checked again: a new slot without a binding makes it `degraded` until you bind it. With `pinned` it stays on its revision until an admin moves it (`PATCH /api/deployments/{id}`). The instructions always come from the file; the slots come from the revision of the Deployment.

## The built-in agents

`agents/deployments.yaml` in the image binds the built-in agents in `default`: `document-assistant` gets `docs → team-docs`, `records → hr-vacations`, `model → local/default, openrouter/default`, `research → research-agent`. Each binding is made as soon as the named resource exists (a model is registered, `team-docs` appears when the owner first opens Data, the HR demo set adds `hr-vacations`). Once you change a built-in Deployment, `yorath sync-agents` and updates never touch it again.

An agent whose logic lives in Dify or in your own code is deployed the same way; its workflow then calls the Deployment's slots with a Deployment key — see [Workflows in Dify or your own code](external-workflows.md).
