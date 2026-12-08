"""Answer a support ticket through Yorath: read the thread, search the contracts, ask the model,
save an internal note. The Deployment key decides the Namespace, the contracts and the queue.

    YORATH_URL=https://yorath.example YORATH_KEY=yrd_... python contract_support_client.py 42 run-1
"""

import asyncio
import json
import os
import sys

import httpx


async def call(http, slot, operation, run, body, idempotency_key=None):
    headers = {"X-Yorath-Run": run}
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    r = await http.post(f"/api/v1/slots/{slot}/{operation}", json=body, headers=headers)
    return r.status_code, r.json()


async def answer_ticket(http, ticket_id, run):
    status, thread = await call(http, "conversation", "read_thread", run, {"ticket_id": ticket_id})
    if status != 200:
        return status, thread
    question = thread["result"]["structured"]["articles"][0]["body"]
    status, found = await call(http, "contracts", "search", run, {"query": question})
    if status != 200 or not found["result"].get("citations"):
        return status, found
    source = found["result"]["citations"][0]
    messages = [
        {"role": "system", "content": "Answer from the contract passages only, in one sentence."},
        {"role": "user", "content": f"{found['result']['content']}\n\nQuestion: {question}"},
    ]
    r = await http.post("/v1/chat/completions", json={"messages": messages},
                        headers={"X-Yorath-Run": run})  # fmt: skip
    if r.status_code != 200:
        return r.status_code, r.json()
    answer = r.json()["choices"][0]["message"]["content"]
    note = f"{answer}\n\nSource: {source['filename']} (document {source['document_id']})"
    body = {"ticket_id": ticket_id, "body": note}
    return await call(http, "conversation", "create_internal_note", run, body, f"{run}:note")


async def main(ticket_id, run):
    headers = {"Authorization": f"Bearer {os.environ['YORATH_KEY']}"}
    async with httpx.AsyncClient(base_url=os.environ["YORATH_URL"], headers=headers) as http:
        print(json.dumps(await answer_ticket(http, ticket_id, run), indent=2))


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]), sys.argv[2]))
