---
title: A runtime behind the Namespace gateway
description: "Put Dify, LangGraph or your own code into the network of a Namespace: it reaches only the systems you described, never holds their secrets, and every refused or changing call is in the journal."
---

A workflow engine or your own program can call any system: a CRM, a mailbox, a model provider. With the **Namespace gateway**, Yorath does not need a connector for each of them. The runtime runs in a network that has no way out except the gateway, and the gateway lets through only what the admin of the Namespace described as a **resource**.

You choose the runtime: Dify, LangGraph, a Python script. Yorath does not look inside it. It controls the boundary.

## What the gateway does

| The gateway does | The gateway does not see |
|---|---|
| refuses every address no resource describes | which scenario or run made the call |
| replaces the Namespace token with the real secret of the resource | the meaning of an operation: it sees the address, the method and the headers |
| replaces the address in the scenario with the real address | a call that does not go through the proxy: it fails with a network error and is not in the journal |
| refuses a write to a resource opened for reading only | what the runtime does with the data it received |
| records every refusal, every new address and every changing call | |

The runtime knows one secret: the **Namespace token**. Real passwords and API keys stay in the secret store of Yorath.

## 1. Turn the gateway on

```
yorath namespace egress mode enforce -n alpha
yorath namespace egress token -n alpha
```

The token is printed once. The mode is one of:

- `off` — no gateway (the default);
- `enforce` — only described resources are reachable;
- `learn` — unknown addresses pass and are recorded. The Namespace is open: use it for debugging with test data, then describe what was recorded and switch to `enforce`.

Turning the gateway on creates the resource `yorath`: the address `yorath.<namespace>.yorath.internal` leads to the operations API and the models of Yorath (see [Workflows in Dify or your own code](external-workflows.md)). You can disable it; you cannot change or remove it.

While the gateway is on, the keys of the Namespace — Deployment keys and the API keys users issued in it — work only through it: a call that reaches Yorath any other way is refused with `gateway_required`, so a key that leaked out of the network of the Namespace opens nothing. A key of another Namespace, `default` included, presented through the gateway is refused with `key_of_another_namespace`. Both refusals are in the journal. To try a key by hand, call from the network of the Namespace:

```
docker run --rm --network yorath_ns_alpha -e HTTP_PROXY=http://gateway:3128 curlimages/curl \
  -H "Authorization: Bearer $KEY" http://yorath.alpha.yorath.internal/v1/models
```

An API key issued in a Namespace calls the models granted to that Namespace and no other (`yorath namespace grant model <model> alpha --op invoke`).

## 2. Describe the resources

A resource is a description, not code:

```
echo "$CRM_API_KEY" | yorath namespace egress resource add crm -n alpha \
  --host crm.alpha.yorath.internal --upstream https://crm.example.com \
  --access read --auth bearer --secret-stdin
```

| Field | Meaning |
|---|---|
| `--host` | the address the scenario calls: `host`, `host:port`, or `.suffix` for a whole domain. An exact address wins over a suffix |
| `--upstream` | the real address. Without it the call goes to the address as written |
| `--access` | `read` lets through `GET`, `HEAD` and `OPTIONS` only; `write` lets through every method |
| `--auth` | how the secret is sent: `bearer`, `basic`, or `header` with `--header` and `--prefix` |
| `--path` | path prefixes the resource opens; without it every path is open |
| `--kind` | `local_data`, `local_model` or `external_service`: the group shown in the panel |

The same scenario then works in another Namespace without a change: there the resource `crm` points to another system with another secret.

For well-known services there is a catalog of checked addresses. A template opens nothing by itself:

```
yorath namespace egress template list
yorath namespace egress template apply pypi -n alpha
```

A resource made of a template is read-only.

Give a real secret the least rights it needs. The gateway tells reading from writing by the method of the request; a secret that can only read protects you where the method does not reflect the action.

## 3. Connect the runtime

```
yorath namespace egress status -n alpha
yorath namespace egress ca -n alpha > yorath-ns-alpha.pem
```

`status` prints the Docker network of the Namespace and the proxy address. Attach the containers of the runtime to that network only, set `HTTP_PROXY` and `HTTPS_PROXY` to the proxy, and add the certificate to their trusted roots (for Python: `SSL_CERT_FILE` or `REQUESTS_CA_BUNDLE`).

In the scenario use the address of the resource and the Namespace token where the real system expects its key:

```
GET https://crm.alpha.yorath.internal/api/contacts
Authorization: Bearer <Namespace token>
```

## Addresses the runtime asked for

A refused address is not lost. It becomes a **resource request**: the address, how many times it was called, and a template of the catalog if one fits.

```
yorath namespace egress request list -n alpha
yorath namespace egress request approve api.example.org -n alpha --name example-api --access read
yorath namespace egress request dismiss tracker.example.net -n alpha
```

Approving makes a resource of the address, and the runtime reaches it within seconds, without a restart. A dismissed address stays closed, in mode `learn` as well, and asks no more. In mode `learn` every new address the runtime reached is recorded the same way, with the state `learned`: this is the list to describe before you switch to `enforce`.

## In the panel

An `admin` of a Namespace does all of the above without a terminal, on the page **Namespaces** of the chosen Namespace. The menu shows two of its tabs under the item: **Network** and **Requests**, the second with the number of addresses that wait for a decision.

| Tab | What is there |
|---|---|
| Models | The models granted to the Namespace, their data classes and the Deployments where each is bound. The owner grants a model and takes it back here |
| Keys | The three kinds of keys in one place: the Namespace token (issued or not), the Deployment keys and the API keys issued in the Namespace. An `admin` issues an API key of their own and revokes any API key of the Namespace |
| Network | The mode (Off, Enforce, Learn), the state of the gateway, the Docker network, the proxy address, the root certificate, a new Namespace token, the resources and the template catalog |
| Requests | The addresses the runtime asked for, by state. The card of a request shows the last refusals from the journal; from it the request is approved (it becomes a resource) or dismissed |

A secret and a token are written in the panel and never shown again: a new token and a new API key appear once, right after they are issued. A resource from a template is open for reading; a mail resource is shown in the table and is changed from the CLI.

## What the journal keeps

| Event | When |
|---|---|
| `egress.blocked` | a request was refused: the address, the method, the path and the reason |
| `egress.learned` | mode `learn` let a new address through, once per address |
| `egress.failed` | the real system of a resource did not answer |
| `egress.allowed` | a call that may change a system passed: one event per call, with the path and the answer code |

Allowed reads are counted by the hour: Namespace → resource → address. No event holds the token, a secret, a request body or a query string. Calls through the resource `yorath` are in the journal of Yorath itself, as runs of the Deployment.

## Mail

A mailbox is a resource with its own port of the gateway:

```
echo "$MAILBOX_PASSWORD" | yorath namespace egress resource add inbox -n alpha \
  --protocol imap --port 993 --host mail.alpha.yorath.internal \
  --upstream imap.example.com:993 --access read --secret-stdin
```

The runtime connects to `mail.alpha.yorath.internal:993` with TLS and the Namespace token as the password. With `--access read` the gateway cuts the connection before a command that changes the mailbox (`STORE`, `EXPUNGE`, `APPEND`, `DELE` and the like) reaches the server; a read-only `smtp` resource refuses every connection. Adding or removing a mail resource restarts the gateway of the Namespace.

## What is always closed

Whatever the mode, including `learn`:

- the metadata address of a VPS (`169.254.0.0/16`); a resource cannot point to it;
- private networks and the services of Yorath itself, unless a resource names them as its real address.
- the real address of a resource, called directly: it is reached through the resource only, with its right, its paths and its journal.

## When the core is not reachable

A gateway that has never received its settings refuses everything. A running gateway keeps its last settings for 10 minutes and then refuses everything until the core answers again. A change of a resource, the mode or the token takes effect within 10 seconds.
