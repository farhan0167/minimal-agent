"""The `grep` tool — searches the contents of the session's files."""

from ....files import Files, SearchMatch
from ...base import BaseTool
from ...context import ToolContext
from ...results import ValidationErr, ValidationOk, ValidationResult
from .._filesystem import NO_FILES, truncate_text
from .schema import GrepInput

MAX_RESULTS = 100


class Grep(BaseTool[GrepInput, dict]):
    name = "grep"
    input_schema = GrepInput
    is_read_only = True

    async def validate(self, args: GrepInput, ctx: ToolContext) -> ValidationResult:
        if ctx.session.files is None:
            return ValidationErr(NO_FILES)
        if not args.pattern.strip():
            return ValidationErr("Pattern cannot be empty.")
        if args.context_lines is not None and args.output_mode != "content":
            return ValidationErr(
                "context_lines is only valid with output_mode='content'."
            )
        return ValidationOk()

    async def invoke(self, args: GrepInput, ctx: ToolContext) -> dict:
        files = ctx.session.files
        matches = await files.search(
            args.pattern,
            path=args.path or "",
            glob=args.glob,
            ignore_case=not args.case_sensitive,
            multiline=args.multiline,
        )
        paths = list(dict.fromkeys(match.path for match in matches))

        if args.output_mode == "files_with_matches":
            return {
                "output_mode": "files_with_matches",
                "content": "",
                "num_files": len(paths),
                "filenames": await _newest_first(files, paths),
                "total_lines": 0,
            }

        if args.output_mode == "count":
            counts = {path: 0 for path in paths}
            for match in matches:
                counts[match.path] += 1
            lines = [f"{path}:{count}" for path, count in counts.items()]
            return {
                "output_mode": "count",
                "content": "\n".join(lines[:MAX_RESULTS]),
                "num_files": len(lines),
                "filenames": [],
                "total_lines": 0,
            }

        text = await _content(files, matches, args.context_lines or 0)
        truncated, total_lines = truncate_text(text)
        return {
            "output_mode": "content",
            "content": truncated,
            "num_files": 0,
            "filenames": [],
            "total_lines": total_lines,
        }

    def render_result_for_assistant(self, out: dict) -> str:
        mode = out["output_mode"]

        if mode == "files_with_matches":
            num = out["num_files"]
            if num == 0:
                return "No files found"
            filenames = out["filenames"]
            result = f"Found {num} file{'s' if num != 1 else ''}\n"
            result += "\n".join(filenames)
            if num > MAX_RESULTS:
                result += (
                    "\n(Results truncated. Consider a more specific path or pattern.)"
                )
            return result

        if mode == "count":
            if out["num_files"] == 0:
                return "No matches found"
            return out["content"]

        if not out["content"]:
            return "No matches found"
        return out["content"]


async def _newest_first(files: Files, paths: list[str]) -> list[str]:
    infos = [info for path in paths if (info := await files.info(path))]
    infos.sort(key=lambda info: (-info.modified, info.path))
    return [info.path for info in infos[:MAX_RESULTS]]


async def _content(files: Files, matches: list[SearchMatch], context: int) -> str:
    """Matching lines as "path:number:text", like ripgrep. With context,
    the lines around them as "path-number-text", and "--" between groups
    that don't touch."""
    matched: dict[str, dict[int, str]] = {}
    for match in matches:
        lines = matched.setdefault(match.path, {})
        for offset, text in enumerate(match.text.split("\n")):
            lines[match.line_number + offset] = text

    out: list[str] = []
    for path, lines in matched.items():
        if not context:
            out.extend(f"{path}:{number}:{text}" for number, text in lines.items())
            continue
        if out:
            out.append("--")
        file_lines = (await files.read(path)).decode("utf-8", "replace").splitlines()
        shown = sorted(
            {
                near
                for number in lines
                for near in range(number - context, number + context + 1)
                if near in lines or 1 <= near <= len(file_lines)
            }
        )
        previous = None
        for number in shown:
            if previous is not None and number != previous + 1:
                out.append("--")
            if number in lines:
                out.append(f"{path}:{number}:{lines[number]}")
            else:
                out.append(f"{path}-{number}-{file_lines[number - 1]}")
            previous = number
    return "\n".join(out)
