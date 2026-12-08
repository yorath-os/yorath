---
title: Your own agent
description: "Create an agent from a built-in one in the panel: one Markdown file with its model, tools, data and instructions."
---

You need: Yorath installed and signed in as the owner or an admin of the Namespace selected in the menu.

1. Open Agents → All agents and pick the built-in agent closest to what you need — for example `document-assistant` for answers from your documents.
2. Click "Create from this". The form opens with that agent's settings.
3. Give it a Name and a Description, write the Instruction, and tick only the Sources, Tools and Models the agent really needs. The form offers the sources of the selected Namespace and the ones granted to it, and the models granted to it.
4. Click "Save". The agent appears in the list and in Chat.

Yorath keeps the agent as one Markdown file — the header holds its slots (`docs`, `records`, `web`, `model`: what kind of data and tools it needs), the text is the instruction — and creates its Deployment in the selected Namespace, which binds the slots to what you ticked. The keys are in [Agent file format](../reference/agent-file-format.md), the bindings in [Deployments](deployments.md).

It worked if the new agent answers in Chat, and Journal shows its run with its own name, the model call and the access checks.

If it didn't: the form shows why it was not saved (for example, a name that is already taken).

To reach the agent from a script or a bot, tick "Can be called with an API key" under External calls and create an agent key — see [curl and Telegram](curl-and-telegram.md#agent-over-an-api-key).
