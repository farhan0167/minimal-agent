"""The agent's prompt: a template rendered once per session, with the host's
variables and the framework's built-in variables."""

from .built_ins import Value

__all__ = ["Value"]
