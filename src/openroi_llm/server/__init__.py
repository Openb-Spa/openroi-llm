"""The server layer (spec 002): an ASGI application over the call function, and the start command.

``app`` moves bytes between the ASGI server and ``core.call.handle_call`` and
reports a client that left; every rule of the client API lives in the call.
``start`` loads the configuration, opens the event file and the log, and runs
``uvicorn``: it is the one module of the engine that imports it (ADR-020).
"""
