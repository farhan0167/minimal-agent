"""Tests for `minimal-agent render`."""

import json
from pathlib import Path

import pytest

from minimal_agent.prompt.render import main


def _template(folder: Path) -> Path:
    (folder / "pro.md").write_text("Refunds within 60 days.")
    prompt = folder / "support.md"
    prompt.write_text(
        "You serve {{ company }}.\n"
        '{% if plan == "pro" %}\n{% include "pro.md" %}\n{% endif %}\n'
        "{% if locale is defined %}Answer in {{ locale }}.{% endif %}\n"
    )
    return prompt


def test_prints_the_rendered_prompt(tmp_path: Path, capsys):
    code = main(
        [
            "render",
            str(_template(tmp_path)),
            "--var",
            "company=Acme",
            "--var",
            "plan=pro",
        ]
    )

    out, err = capsys.readouterr()
    assert code == 0
    assert out == "You serve Acme.\nRefunds within 60 days.\n"
    assert "Gathered: nothing" in err
    assert "Used but not given: locale" in err


def test_variables_from_a_file_and_json_values(tmp_path: Path, capsys):
    (tmp_path / "vars.json").write_text(json.dumps({"company": "Acme"}))
    prompt = tmp_path / "p.md"
    prompt.write_text("{{ company }} has {{ seats + 1 }} seats.")

    code = main(
        [
            "render",
            str(prompt),
            "--vars",
            str(tmp_path / "vars.json"),
            "--var",
            "seats=40",
        ]
    )

    assert code == 0
    assert capsys.readouterr().out == "Acme has 41 seats.\n"


def test_a_missing_variable_fails_and_says_which(tmp_path: Path, capsys):
    code = main(["render", str(_template(tmp_path)), "--var", "plan=pro"])

    _, err = capsys.readouterr()
    assert code == 1
    assert "'company' is undefined" in err
    assert "Used but not given: company, locale" in err


def test_built_ins_come_from_the_workspace(tmp_path: Path, capsys):
    (tmp_path / "AGENTS.md").write_text("Use tabs.")
    prompt = tmp_path / "p.md"
    prompt.write_text('{% include "builtin/agents_md.md" %}')

    code = main(["render", str(prompt), "--workspace", str(tmp_path)])

    out, err = capsys.readouterr()
    assert code == 0
    assert out == "<agents_md>\nUse tabs.\n</agents_md>\n"
    assert "Gathered: agents_md" in err


def test_the_default_prompt_when_none_is_given(capsys):
    assert main(["render"]) == 0
    out = capsys.readouterr().out
    assert "software engineering" in out.lower()
    assert "{%" not in out


def test_a_bad_var_is_a_usage_error(capsys):
    with pytest.raises(SystemExit) as exit:
        main(["render", "--var", "nope"])
    assert exit.value.code == 2
    assert "expected NAME=VALUE" in capsys.readouterr().err
