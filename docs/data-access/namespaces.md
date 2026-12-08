---
title: Namespaces
description: "Keep the sources, agents, policies and journal of one client or team apart from another's, share a source without copying it, and give people roles per Namespace."
---

A **Namespace** is an isolation boundary, like a Namespace in Kubernetes. Sources, agent Deployments, runs (Executions), policies, API keys and journal records each belong to exactly one Namespace. Models belong to the installation and reach a Namespace only through a grant.

Every installation has the Namespace `default`. It cannot be removed or disabled; everything that existed before Namespaces belongs to it, and the built-in agents run there.

## What isolation means

- A run sees only the sources of its own Namespace and the ones granted to it. It takes its Namespace from its Deployment, never from the request.
- An id of a document, a source or a run from another Namespace is answered exactly like an id that does not exist: `not_found`. The real reason is written to the journal of the asking Namespace as `namespace.denied` (`foreign_namespace`, `grant_missing` or `grant_revoked`), with the kind of resource and without its name or text.
- This check runs in the Gateway before any policy and before the model: a policy never decides about a resource of another Namespace.
- Each Namespace has its own copy of the policies. Changing a policy in one Namespace does not change another.

## Roles

The **owner** creates Namespaces and has the rights of `admin` in all of them. Anyone else sees only the Namespaces they are a member of, and in each one has any combination of roles:

| Role | Can |
|---|---|
| (member without a role) | use the agents of the Namespace in Chat and through API keys |
| `editor` | upload, replace and delete documents of the Namespace's sources |
| `admin` | everything an editor can, plus create and change sources, deploy agents and bind their slots ([Deployments](../agents/deployments.md)), manage members and roles, grant sources to other Namespaces, see the Namespace's journal and change its policies |
| `approver`, `operator` | accepted and stored; they give no extra rights yet |

A user without membership gets `403` for the Namespace and sees none of its sources, agents or journal. A new user created by the owner becomes a member (without roles) of the Namespace selected at that moment.

## Choose a Namespace

The panel has a Namespace selector at the bottom of the menu. Agents, Data, Journal, Policies, Chat and API keys work in the selected Namespace; the menu shows only what your roles there allow. The API takes the Namespace from the header `X-Yorath-Namespace` (`default` when it is absent).

## Create a Namespace and add people

1. Namespaces → New Namespace: a name of lowercase letters, digits and `-`, up to 63 characters. Only the owner can create one; it gets the default policy set.
2. Select the Namespace, then Namespaces → Members of … : enter a login, tick the roles and save. Saving again replaces the roles.

From the server: `yorath namespace create alpha`, `yorath namespace member alpha anna --role admin`, `yorath namespace list`.

It worked if the new admin, after selecting the Namespace, sees Data, Journal, Policies and Namespaces, and an admin of another Namespace gets "No access" there.

## Share a source with a grant

A source stays in its Namespace and is indexed once; a grant lets another Namespace use it for chosen operations:

| Operation | What it opens |
|---|---|
| `search` | passages of the source in `search_docs` |
| `read` | a whole document by its id in `read_doc` |
| `query` | rows of a table source in `query_records` |

1. Select the Namespace of the source (you need `admin` there).
2. Namespaces → Grants: choose the source, type the receiving Namespace, tick the operations, Grant.
3. In the receiving Namespace, its admin binds the granted source to a slot of a Deployment, for example `yorath deploy bind document-assistant -n alpha --bind docs=team-docs,shared/regulations` (see [Deployments](../agents/deployments.md)). The agent file does not change.

A grant does not raise any data-class ceiling: the `max_class` of the slot, the policies and the model's allowed classes still apply. To change the operations, revoke the grant and grant again. A revoked grant closes the source on the next call; the next search records `namespace.denied` with `grant_revoked`, and the Deployment bound to it becomes `degraded` with `operation_not_granted` until the source is granted again or unbound.

From the server: `yorath namespace grant source shared/regulations alpha --op search`, and the same command with `--revoke`.

## Models

A Model Resource belongs to the installation. Every model is granted to `default` when it is registered, so the installation works as before. Another Namespace gets a model only when the owner grants it (`invoke`); without a grant the call is refused with `model_not_granted` before the provider is called, and the model is not offered in that Namespace's chat menu or in `/v1/models` for its keys.

`yorath namespace grant model local/default alpha --op invoke`

## Not yet

A Namespace cannot be deleted (only disabled by the owner: a disabled Namespace starts no runs), resources do not move between Namespaces, there are no per-Namespace quotas and no custom roles.
