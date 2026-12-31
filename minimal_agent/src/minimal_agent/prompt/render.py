"""`minimal-agent render`: print the prompt a session would get, without
starting one.

    minimal-agent render prompts/support.md --var plan=enterprise --var locale=de
    minimal-agent render prompts/support.md --vars user.json --workspace ./repo
    minimal-agent render --workspace .        # the default prompt

The rendered prompt goes to stdout. What was gathered, and the names the
template uses that weren't given, go to stderr.
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

from jinja2 import TemplateError

from ..agent.agent import DEFAULT_PROMPT
from ..agent.scope import NullScope
from ..agent.view import SessionView
from ..agent.workspace import Workspace
from ..files import LocalFiles
from ..shell import LocalShell
from .built_ins import BUILT_IN, Value
from .template import RESERVED, PromptTemplate


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="minimal-agent")
    commands = parser.add_subparsers(dest="command", required=True)
    render = commands.add_parser(
        "render", help="print the prompt a session would get, without starting one"
    )
    render.add_argument(
        "prompt",
        nargs="?",
        type=Path,
        help="the template; the default prompt if left out",
    )
    render.add_argument(
        "--var",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="a variable; VALUE is read as JSON when it is JSON, else as text",
    )
    render.add_argument(
        "--vars", type=Path, metavar="FILE", help="variables from a JSON object"
    )
    render.add_argument(
        "--workspace",
        type=Path,
        metavar="FOLDER",
        help="the session's files and shell; without it, built-ins are empty",
    )
    args = parser.parse_args(argv)
    try:
        variables = _variables(args.vars, args.var)
    except (OSError, ValueError) as e:
        parser.error(str(e))
    return asyncio.run(
        _render(args.prompt or DEFAULT_PROMPT, variables, args.workspace)
    )


def _variables(file: Path | None, pairs: list[str]) -> dict[str, Value]:
    variables: dict[str, Value] = {}
    if file is not None:
        loaded = json.loads(file.read_text())
        if not isinstance(loaded, dict):
            raise ValueError(f"{file} must hold a JSON object")
        variables.update(loaded)
    for pair in pairs:
        name, sep, value = pair.partition("=")
        if not sep or not name:
            raise ValueError(f"--var {pair!r}: expected NAME=VALUE")
        try:
            variables[name] = json.loads(value)
        except json.JSONDecodeError:
            variables[name] = value
    return variables


async def _render(
    prompt: Path, variables: dict[str, Value], folder: Path | None
) -> int:
    try:
        template = PromptTemplate(prompt)
    except (TemplateError, OSError) as e:
        print(f"minimal-agent: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    not_given = sorted(template.uses - RESERVED - set(variables))
    shell = LocalShell(folder) if folder is not None else None
    workspace = Workspace(
        files=LocalFiles(folder) if folder is not None else None, shell=shell
    )
    session = SessionView(scope=NullScope(), workspace=workspace, variables=variables)
    try:
        rendered = await template.render(session, variables)
    except (TemplateError, TypeError, ValueError, OSError) as e:
        print(f"minimal-agent: {type(e).__name__}: {e}", file=sys.stderr)
        if not_given:
            print(f"Used but not given: {', '.join(not_given)}", file=sys.stderr)
        return 1
    finally:
        if shell is not None:
            await shell.close()
    print(rendered)
    gathered = [name for name in BUILT_IN if name in template.uses]
    print(f"\nGathered: {', '.join(gathered) or 'nothing'}", file=sys.stderr)
    if not_given:
        print(f"Used but not given: {', '.join(not_given)}", file=sys.stderr)
    return 0
