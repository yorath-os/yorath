---
name: contract-support
description: Drafts an internal answer to a support ticket from the customer's contract
runtime: dify
mode: autonomous
hosting: external
requires:
  contracts: {kind: data, operations: [search, read], max_class: confidential}
  conversation: {kind: channel, operations: [read_thread, create_internal_note]}
  model: {kind: model, max_class: confidential}
triggers: [external]
---
The workflow lives in Dify (or in your own code): it reads the ticket thread, searches the
contracts of its Namespace, asks the model and saves the answer as an internal note for an
operator. Yorath runs none of it; this file declares what the workflow may use, and the
Deployment of each Namespace binds the slots to its own contracts, queue and model.
