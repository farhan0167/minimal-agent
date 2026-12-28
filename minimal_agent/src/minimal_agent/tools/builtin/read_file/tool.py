"""The `read_file` tool — reads a file from the session's files.

Text files come back as numbered lines. Image files (png/jpg/gif/webp) and
PDFs come back multimodally: the tool-result message carries a text pointer,
and the actual image bytes ride a trailing user message the agent loop appends
(the Chat Completions API forbids non-text on a `tool` message). PDFs are
rasterized to one image per page. See
[.claude/specifications/multimodal-tool-results.md](../../../../.claude/specifications/multimodal-tool-results.md).
"""

from pathlib import PurePosixPath

from ....llm.types import ContentPart, ImagePart, ImageUrl
from ...base import BaseTool
from ...context import ToolContext
from ...results import ValidationErr, ValidationOk, ValidationResult
from .._filesystem import MAX_FILE_SIZE_BYTES, file_info
from .helpers import (
    IMAGE_MIME_BY_SUFFIX,
    image_to_data_uri,
    pdf_to_data_uris,
    read_text_content,
)
from .schema import ReadFileInput


class ReadFile(BaseTool[ReadFileInput, dict]):
    name = "read_file"
    input_schema = ReadFileInput
    is_read_only = True

    async def validate(self, args: ReadFileInput, ctx: ToolContext) -> ValidationResult:
        info = await file_info(ctx, args.file_path)
        if isinstance(info, ValidationErr):
            return info
        if info is None:
            return ValidationErr(f"File not found: {args.file_path}")

        # The size guard is text-specific: it exists so an oversized text file
        # is read via offset/limit rather than in one shot. Images/PDFs can't
        # be line-sliced, so the guard (and its advice) doesn't apply to them.
        suffix = PurePosixPath(info.path).suffix.lower()
        is_binary_read = suffix == ".pdf" or suffix in IMAGE_MIME_BY_SUFFIX
        if not is_binary_read and args.offset is None and args.limit is None:
            if info.size > MAX_FILE_SIZE_BYTES:
                return ValidationErr(
                    f"File is {info.size:,} bytes (limit: {MAX_FILE_SIZE_BYTES:,}). "
                    f"Use offset/limit to read a portion."
                )

        return ValidationOk()

    async def invoke(self, args: ReadFileInput, ctx: ToolContext) -> dict:
        files = ctx.session.files
        info = await files.info(args.file_path)
        data = await files.read(args.file_path)
        ctx.session.workspace.file_versions[info.path] = info.version
        suffix = PurePosixPath(info.path).suffix.lower()

        if suffix == ".pdf":
            # May raise PdfSupportUnavailable → dispatcher surfaces it as a
            # tool error the model can read.
            return {
                "kind": "pdf",
                "path": info.path,
                "data_uris": pdf_to_data_uris(data),
            }

        mime = IMAGE_MIME_BY_SUFFIX.get(suffix)
        if mime is not None:
            return {
                "kind": "image",
                "path": info.path,
                "data_uris": [image_to_data_uri(data, mime)],
            }

        result = read_text_content(
            data.decode("utf-8"), offset=args.offset, limit=args.limit
        )
        result["kind"] = "text"
        return result

    def render_result_for_assistant(self, out: dict) -> str:
        # For image/PDF the bytes ride the trailing user message the loop
        # appends; this tool-result message is the mandatory text pointer.
        if out["kind"] == "image":
            return f"Read image {out['path']} — attached as the following message."
        if out["kind"] == "pdf":
            n = len(out["data_uris"])
            return (
                f"Read PDF {out['path']} — {n} page(s) rasterized and attached "
                f"as the following message."
            )
        header = (
            f"Lines {out['start_line']}-"
            f"{out['start_line'] + out['num_lines'] - 1} "
            f"of {out['total_lines']} total"
        )
        return f"{header}\n{out['content']}"

    def render_parts_for_assistant(self, out: dict) -> list[ContentPart]:
        if out["kind"] in ("image", "pdf"):
            return [ImagePart(image_url=ImageUrl(url=uri)) for uri in out["data_uris"]]
        return []
