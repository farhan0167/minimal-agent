"""Tests for PromptTemplate and the built-in partials."""

import asyncio
import datetime
import platform
from pathlib import Path

import pytest
from jinja2 import TemplateNotFound, UndefinedError

from minimal_agent.prompt.built_ins import BUILT_IN
from minimal_agent.prompt.template import RESERVED, PromptTemplate

from ..conftest import bare_view

SKILLS = [{"name": "commit", "description": "Make commits."}]


async def _repo(folder: Path) -> None:
    for args in (
        ("init", "-b", "main"),
        (
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "commit",
            "--allow-empty",
            "-m",
            "init",
        ),
    ):
        proc = await asyncio.create_subprocess_exec(
            "git", *args, cwd=str(folder), stdout=asyncio.subprocess.PIPE
        )
        await proc.communicate()


class TestRender:
    async def test_plain_markdown_renders_as_written(self):
        text = "# Agent\n\nYou help.\n"
        template = PromptTemplate(text)
        assert template.uses == frozenset()
        assert await template.render(bare_view()) == "# Agent\n\nYou help."

    async def test_host_variables(self):
        template = PromptTemplate(
            'Hi {{ company }}.\n{% if plan == "pro" %}\nPro rules.\n{% endif %}\n'
        )
        result = await template.render(bare_view(), {"company": "Acme", "plan": "pro"})
        assert result == "Hi Acme.\nPro rules."

    async def test_misspelled_name_fails(self):
        template = PromptTemplate("Hi {{ compnay }}.")
        with pytest.raises(UndefinedError, match="compnay"):
            await template.render(bare_view(), {"company": "Acme"})

    async def test_optional_variable_with_is_defined(self):
        template = PromptTemplate("{% if plan is defined %}{{ plan }}{% endif %}x")
        assert await template.render(bare_view()) == "x"

    async def test_autoescape_off(self):
        template = PromptTemplate("{{ text }}")
        assert await template.render(bare_view(), {"text": "<b> & </b>"}) == (
            "<b> & </b>"
        )

    async def test_gathered_text_is_not_rendered(self, tmp_path: Path):
        (tmp_path / "AGENTS.md").write_text("Write {{ name }} and {% raw %}.")
        template = PromptTemplate("{{ agents_md }}")
        result = await template.render(bare_view(tmp_path))
        assert result == "Write {{ name }} and {% raw %}."

    async def test_host_variable_text_is_not_rendered(self):
        template = PromptTemplate("{{ name }}")
        result = await template.render(bare_view(), {"name": "{{ 7 * 7 }}"})
        assert result == "{{ 7 * 7 }}"

    @pytest.mark.parametrize("name", sorted(RESERVED))
    async def test_built_in_name_refused(self, name: str):
        with pytest.raises(ValueError, match=name):
            await PromptTemplate("x").render(bare_view(), {name: "x"})

    async def test_variable_that_is_not_plain_data_refused(self):
        with pytest.raises(TypeError, match="'when'"):
            await PromptTemplate("x").render(bare_view(), {"when": object()})


class TestUses:
    def test_only_names_the_template_references(self):
        template = PromptTemplate('{{ plan }}{% include "builtin/git_status.md" %}')
        assert template.uses == {"plan", "git_status"}

    def test_names_in_own_includes(self, tmp_path: Path):
        (tmp_path / "policy.md").write_text("{{ company }}")
        (tmp_path / "prompt.md").write_text('{% include "policy.md" %}')
        assert PromptTemplate(tmp_path / "prompt.md").uses == {"company"}

    def test_dynamic_include_uses_every_built_in(self, tmp_path: Path):
        (tmp_path / "prompt.md").write_text(
            '{% include "policies/" ~ locale ~ ".md" %}'
        )
        assert PromptTemplate(tmp_path / "prompt.md").uses >= RESERVED

    async def test_gathers_only_what_is_used(self, monkeypatch, tmp_path: Path):
        called: list[str] = []
        for name in list(BUILT_IN):

            async def fake(session, name=name):
                called.append(name)
                return ""

            monkeypatch.setitem(BUILT_IN, name, fake)
        await PromptTemplate("{{ agents_md }}").render(bare_view(tmp_path))
        assert called == ["agents_md"]


class TestIncludes:
    async def test_from_the_prompt_folder(self, tmp_path: Path):
        (tmp_path / "refunds.md").write_text("Refunds within 30 days.")
        (tmp_path / "prompt.md").write_text('Rules:\n{% include "refunds.md" %}\n')
        result = await PromptTemplate(tmp_path / "prompt.md").render(bare_view())
        assert result == "Rules:\nRefunds within 30 days."

    async def test_computed_name(self, tmp_path: Path):
        (tmp_path / "policies").mkdir()
        (tmp_path / "policies" / "de.md").write_text("Antworte auf Deutsch.")
        (tmp_path / "prompt.md").write_text(
            '{% include "policies/" ~ locale ~ ".md" %}'
        )
        template = PromptTemplate(tmp_path / "prompt.md")
        result = await template.render(bare_view(), {"locale": "de"})
        assert result == "Antworte auf Deutsch."

    async def test_text_prompt_cannot_include_own_files(self):
        with pytest.raises(TemplateNotFound):
            await PromptTemplate('{% include "refunds.md" %}').render(bare_view())


class TestSkills:
    async def test_added_at_the_end_when_unused(self):
        result = await PromptTemplate("You help.", skills=SKILLS).render(bare_view())
        assert result.startswith("You help.\n\n<skills>\n")
        assert result.endswith("- commit: Make commits.\n</skills>")

    async def test_not_added_twice_when_used(self):
        template = PromptTemplate(
            '{% include "builtin/skills.md" %}\nYou help.', skills=SKILLS
        )
        result = await template.render(bare_view())
        assert result.count("<skills>") == 1
        assert result.endswith("You help.")

    async def test_nothing_without_skills(self):
        assert await PromptTemplate("You help.").render(bare_view()) == "You help."


class TestPartials:
    """Each partial renders nothing when its variable is empty, and its
    block when it isn't."""

    @pytest.mark.parametrize(
        "partial",
        ["workspace", "agents_md", "git_status", "directory_tree", "skills"],
    )
    async def test_empty_renders_nothing(self, partial: str):
        template = PromptTemplate(f'{{% include "builtin/{partial}.md" %}}')
        assert await template.render(bare_view()) == ""

    async def test_workspace(self, tmp_path: Path):
        rendered = await PromptTemplate('{% include "builtin/workspace.md" %}').render(
            bare_view(tmp_path)
        )
        assert rendered == (
            "<workspace>\n"
            f"Working directory: {tmp_path}\n"
            f"Platform: {platform.system().lower()}\n"
            "File paths: relative to the root of your files, such as notes/todo.md\n"
            f"Date: {datetime.date.today().isoformat()}\n"
            "Is git repo: no\n"
            "</workspace>"
        )

    async def test_agents_md(self, tmp_path: Path):
        (tmp_path / "AGENTS.md").write_text("Use tabs.\n\nRun make test.")
        rendered = await PromptTemplate('{% include "builtin/agents_md.md" %}').render(
            bare_view(tmp_path)
        )
        assert rendered == "<agents_md>\nUse tabs.\n\nRun make test.\n</agents_md>"

    async def test_git_status(self, tmp_path: Path):
        await _repo(tmp_path)
        (tmp_path / "new.txt").write_text("")
        rendered = await PromptTemplate('{% include "builtin/git_status.md" %}').render(
            bare_view(tmp_path)
        )
        lines = rendered.splitlines()
        assert lines[:7] == [
            "<git_status>",
            "As of the start of this session. Run git to check the current state.",
            "Branch: main",
            "",
            "Status:",
            "?? new.txt",
            "",
        ]
        assert lines[7] == "Recent commits:"
        assert lines[8].endswith(" init")
        assert lines[9:] == ["</git_status>"]

    async def test_git_status_with_more_than_fit(self, monkeypatch):
        async def git_status(session):
            return {"branch": "", "status": [" M a"], "more": 2, "commits": []}

        monkeypatch.setitem(BUILT_IN, "git_status", git_status)
        template = PromptTemplate('{% include "builtin/git_status.md" %}')
        rendered = await template.render(bare_view())
        assert rendered.splitlines() == [
            "<git_status>",
            "As of the start of this session. Run git to check the current state.",
            "",
            "Status:",
            " M a",
            "... (2 more)",
            "</git_status>",
        ]

    async def test_directory_tree(self, tmp_path: Path):
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "main.py").write_text("")
        (tmp_path / "README.md").write_text("")
        rendered = await PromptTemplate(
            '{% include "builtin/directory_tree.md" %}'
        ).render(bare_view(tmp_path))
        assert rendered == (
            "<directory_tree>\nsrc/\n  main.py\nREADME.md\n</directory_tree>"
        )

    async def test_skills(self):
        rendered = await PromptTemplate(
            '{% include "builtin/skills.md" %}', skills=SKILLS
        ).render(bare_view())
        assert rendered == (
            "<skills>\n"
            "The following skills are available. Call the `skill` tool with the "
            "skill name to load the full instructions:\n"
            "\n"
            "- commit: Make commits.\n"
            "</skills>"
        )
