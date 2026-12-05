"""openroi-llm: an LLM gateway engine, open and compatible with LiteLLM.

The engine is a library with a server on top: its core never imports the
server layer (spec 002, business rule 7).
"""

from importlib.metadata import version

__all__ = ["__version__"]

__version__ = version("openroi-llm")
