"""Result types for the validation stage of the pipeline.

Kept as a tiny closed union so future variants can be added without
breaking the `Ok | Err` shape.
"""

from dataclasses import dataclass
from typing import Literal, Union


@dataclass
class ValidationOk:
    ok: Literal[True] = True


@dataclass
class ValidationErr:
    message: str
    ok: Literal[False] = False


ValidationResult = Union[ValidationOk, ValidationErr]
