---
title: Local and external models
description: "The local model is the default; an external model through OpenRouter is used only for the data classes it is allowed."
---

Yorath answers with a **local model** by default: it runs in Ollama on your server, and nothing leaves the server. The setup wizard picks it for your hardware — `gemma4:e2b` without a GPU, `qwen3.5:9b` with one — see [Tested models and hardware](tested.md).

An **external model** is optional. Add an OpenRouter key on the wizard's "External services" step and confirm that you agree to send data to it. Then any agent can use it: bind it to the agent's `model` slot with "Change bindings" on the agent's card (Agents → the agent), Hermes and OpenClaw included; the Developer Agent uses it by default. Its context window comes from the OpenRouter catalog (up to 131,072 tokens). For clients of `/v1`, the key's models decide: see [API](../reference/api.md).

After setup, the owner can add or replace the OpenRouter key under **System → Configuration**. Enter the new key, confirm consent and save. **Configured** indicates that a key is stored. The next OpenRouter request uses the saved key.

## The agent's model

An agent uses the models bound to the `model` slot of its Deployment in the Namespace; the first one
is its default (see [Deployments](../agents/deployments.md)). Change it on the agent's card with
"Change bindings", or with `yorath agent model <agent> <model>` for the Deployment in `default`
(`default` to go back to `local/default`). The change applies to the next requests of that Namespace
only; a connected agent (Hermes, OpenClaw) gets the model in its own settings and keeps its memory and
bot. Hermes and OpenClaw need a context window of at least 65,536 tokens: a smaller model is refused
with the reason. The default model must allow the class of the agent's slots: a Document Assistant
reading Confidential data cannot have an external model as its default (`model_class_too_low`), but
can have it as a second model that the user picks in the chat. The chat shows the agent's model
above the conversation.

## What may go to an external model

A model is a resource with allowed data classes. The external model accepts only **Public** and **Internal** data by default. If a conversation holds Confidential data (for example, the agent read the vacation table), a call to the external model is **blocked with a reason** — Yorath never quietly answers with another model. The denial is in Journal → Denials.

| | Local | External (OpenRouter) |
|---|---|---|
| Where it runs | your server | the provider's servers |
| Data classes | all | Public, Internal |
| Cost | your hardware | per token, shown on the Desk |
| Needs | 8 GB RAM; a GPU for long contexts | a key and your consent |

Some countries are blocked by OpenRouter; see [Web search behind a proxy](../operate/web-search-behind-a-proxy.md).

To change the local model: [Add or replace a model](add-or-replace.md).
