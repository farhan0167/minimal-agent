"""PromptTemplate: the agent's prompt as a Jinja template, rendered once per
session with the host's variables and the built-ins the template uses."""

import asyncio
import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from jinja2 import (
    BaseLoader,
    ChoiceLoader,
    Environment,
    FileSystemLoader,
    PackageLoader,
    PrefixLoader,
    StrictUndefined,
    TemplateNotFound,
    meta,
)

from .built_ins import BUILT_IN, Value, check_plain

if TYPE_CHECKING:
    from ..agent.view import SessionView

BUILTIN_PREFIX = "builtin"
SKILLS = "skills"
RESERVED = frozenset(BUILT_IN) | {SKILLS}


class PromptTemplate:
    """A prompt given as text or as a file. A file's includes come from its
    own folder; `builtin/...` names the framework's partials, for both.

    Rendering is strict: a name the template uses that has no value fails
    the render. Text in the variables is inserted as text, never rendered
    as a template.
    """

    def __init__(
        self, source: str | Path, *, skills: list[dict[str, Value]] | None = None
    ) -> None:
        loaders: list[BaseLoader] = [
            PrefixLoader(
                {BUILTIN_PREFIX: PackageLoader("minimal_agent", "prompt/builtin")}
            )
        ]
        if isinstance(source, Path):
            loaders.append(FileSystemLoader(source.parent))
        self._environment = Environment(
            loader=ChoiceLoader(loaders),
            undefined=StrictUndefined,
            autoescape=False,
            trim_blocks=True,
            lstrip_blocks=True,
        )
        if isinstance(source, Path):
            self._template = self._environment.get_template(source.name)
            text = source.read_text()
        else:
            self._template = self._environment.from_string(source)
            text = source
        self._skills = skills or []
        self._uses, sources = self._walk(text)
        self._sha256 = hashlib.sha256(
            json.dumps([sources, self._skills], sort_keys=True).encode()
        ).hexdigest()

    @property
    def uses(self) -> frozenset[str]:
        """The names the template and the files it includes use. Every
        built-in, when an include's name is computed at render time."""
        return self._uses

    @property
    def sha256(self) -> str:
        """A hash of the template, the files it includes by a fixed name,
        and the skills: what a saved prompt was rendered from. Files
        included by a computed name aren't in it."""
        return self._sha256

    async def render(
        self, session: "SessionView", variables: Mapping[str, Value] | None = None
    ) -> str:
        """Gather the built-ins the template uses and render it with them
        and the host's variables. With skills and no use of `skills`, the
        list is added at the end."""
        variables = dict(variables or {})
        check_variables(variables)
        used = [name for name in BUILT_IN if name in self._uses]
        values = await asyncio.gather(*(BUILT_IN[name](session) for name in used))
        built_in: dict[str, Value] = dict(zip(used, values, strict=True))
        built_in[SKILLS] = self._skills
        for name, value in built_in.items():
            check_plain(name, value)
        rendered = self._template.render(**variables, **built_in)
        if self._skills and SKILLS not in self._uses:
            skills = self._environment.get_template(f"{BUILTIN_PREFIX}/skills.md")
            rendered = rendered.rstrip() + "\n\n" + skills.render(skills=self._skills)
        return rendered.strip()

    def _walk(self, text: str) -> tuple[frozenset[str], list[str]]:
        """The names the template and its includes use, and their sources,
        in the order found."""
        uses: set[str] = set()
        sources: list[str] = []
        seen: set[str] = set()
        dynamic = False
        pending = [text]
        while pending:
            source = pending.pop(0)
            sources.append(source)
            ast = self._environment.parse(source)
            uses |= meta.find_undeclared_variables(ast)
            for name in meta.find_referenced_templates(ast):
                if name is None:
                    dynamic = True
                    continue
                if name in seen:
                    continue
                seen.add(name)
                try:
                    included, _, _ = self._environment.loader.get_source(
                        self._environment, name
                    )
                except TemplateNotFound:
                    continue
                pending.append(included)
        return frozenset(uses | RESERVED if dynamic else uses), sources


def check_variables(variables: Mapping[str, Value]) -> None:
    """Raise unless every host variable is plain data with a name that
    isn't a built-in's."""
    for name, value in variables.items():
        if name in RESERVED:
            raise ValueError(f"variable {name!r} is a built-in; use another name")
        check_plain(name, value)
