"""Zammad connector of Yorath: an MCP server (Streamable HTTP) with two operations.

``read_thread(ticket_id)`` reads the articles of a ticket; ``create_internal_note(ticket_id, body)``
adds an article only helpdesk staff see. There is no operation that answers the customer or opens
a ticket: drafts only, by the set of operations.

The server keeps no settings of its own. Each call carries its Yorath Connection: the token of the
Zammad API in ``Authorization: Bearer``, and the address and queue (Zammad group) in
``X-Yorath-Connection-Config`` (base64 JSON). Before any operation the connector checks that the
ticket is in the queue of the Connection; a ticket of another queue answers ``not_found``, the same
as a missing one, even when the Zammad token could read it.
"""

from yorath_zammad.server import CONFIG_SCHEMA, build_server

__all__ = ["CONFIG_SCHEMA", "build_server"]
