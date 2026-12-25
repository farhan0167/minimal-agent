"""Tool authoring framework and dispatcher.

Authors write `from tools import BaseTool, ToolContext` and implement a
subclass. Concrete tools live under `tools.builtin.<tool_name>`.
"""

from .base import BaseTool, InputModel, Out
from .context import Permission, PermissionCallback, PermissionRequest, ToolContext
from .dispatcher import PENDING_APPROVAL, dispatch
from .results import ValidationErr, ValidationOk, ValidationResult

__all__ = [
    "BaseTool",
    "InputModel",
    "Out",
    "ToolContext",
    "ValidationOk",
    "ValidationErr",
    "ValidationResult",
    "PENDING_APPROVAL",
    "Permission",
    "PermissionCallback",
    "PermissionRequest",
    "dispatch",
]
