"""Conformance suite for OpenAI-compatible LLM gateways.

The suite checks tenant isolation, usage counting and declared failures
against any gateway that speaks the OpenAI wire format. It never imports
the engine it tests (ADR-010).
"""

from importlib.metadata import version

__all__ = ["__version__"]

__version__ = version("openroi-llm-conformance")
