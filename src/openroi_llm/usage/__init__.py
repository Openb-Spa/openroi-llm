"""Usage: reading the provider's usage block and making the disjoint counters (spec 002).

- ``sse``: splits a stream of server-sent events into events, as the exact bytes
  received, and classifies each event without rebuilding it.
- ``counters``: the provider's usage block, from a body or a stream, and the
  disjoint counters made from it.

Nothing here keeps or returns content: an event's bytes go back to the caller
untouched, and only its kind, its ``usage`` object, and an error's ``code`` and
``type`` are read out of it. This package imports nothing from ``server/``,
``config/`` or ``providers/``.
"""
