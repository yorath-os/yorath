"""Namespace egress gateway (decision 51): the process that stands between a runtime and the world.

``rules`` decides: pure functions over the settings of one Namespace and one request, no input or
output. ``sync`` brings the settings from the core and sends the events back. ``addon`` adapts
both to mitmproxy. Replacing the proxy replaces ``addon`` only.

The package runs in its own image with mitmproxy and nothing else of the core: it imports the
standard library only (``addon`` also mitmproxy) and stays on the syntax of Python 3.12.
"""
