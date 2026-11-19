"""The tools reference cannot drift: `docs/tools.json` is the live servers' tool schemas plus one recorded call per
tool, and these tests fail when the server and the file part ways, or when a field has no description for agents."""

import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from engineering_corpus import tools_schema

FILE = Path(__file__).resolve().parents[1] / "docs" / "tools.json"
REGENERATE = "regenerate it with `uv run python -m engineering_corpus.tools_schema --write docs/tools.json`"


def _undescribed(schema: Any, where: str) -> list[str]:
    """Every property, at any depth (the `$defs` included), that carries no `description`."""
    found: list[str] = []
    if isinstance(schema, dict):
        properties = schema.get("properties")
        if isinstance(properties, dict):
            found += [f"{where}.{name}" for name, body in properties.items() if "description" not in body]
        for key, value in schema.items():
            found += _undescribed(value, f"{where}.{key}")
    elif isinstance(schema, list):
        for position, value in enumerate(schema):
            found += _undescribed(value, f"{where}[{position}]")
    return found


def test_every_argument_and_result_field_has_a_description() -> None:
    # Agents read these descriptions: a field with none is a guess about what it means.
    tools = tools_schema.document({})["tools"]
    missing = [
        path
        for tool in tools
        for kind in ("inputSchema", "outputSchema")
        for path in _undescribed(tool.get(kind), f"{tool['name']}.{kind}")
    ]
    assert missing == []


def test_the_committed_file_is_what_the_servers_say() -> None:
    assert FILE.is_file(), f"{FILE.name} is missing: {REGENERATE}"
    committed = json.loads(FILE.read_text(encoding="utf-8"))
    assert committed == tools_schema.document(tools_schema.read_examples(FILE)), f"{FILE.name} is stale: {REGENERATE}"


def test_every_tool_has_a_recorded_call_that_fits_its_schemas() -> None:
    problems = []
    for tool in json.loads(FILE.read_text(encoding="utf-8"))["tools"]:
        example = tool.get("example")
        if example is None:
            problems.append(f"{tool['name']}: no example")
            continue
        if example["is_error"]:
            problems.append(f"{tool['name']}: the example is an error")
        for kind, value in (("inputSchema", example["arguments"]), ("outputSchema", example["result"])):
            for error in Draft202012Validator(tool[kind]).iter_errors(value):
                problems.append(f"{tool['name']} {kind}: {error.message}")
    assert problems == []


def test_a_new_tool_starts_without_an_example_and_a_recorded_one_is_kept() -> None:
    recorded = {"arguments": {}, "result": {"version": "0.0.1"}, "is_error": False}
    fresh = {tool["name"]: tool for tool in tools_schema.document({})["tools"]}
    kept = {tool["name"]: tool for tool in tools_schema.document({"corpus_status": recorded})["tools"]}
    assert "example" not in fresh["corpus_status"]
    assert kept["corpus_status"]["example"] == recorded
    assert {name: tool for name, tool in kept.items() if name != "corpus_status"} == {
        name: tool for name, tool in fresh.items() if name != "corpus_status"
    }


def test_an_example_for_a_tool_the_server_no_longer_has_is_an_error() -> None:
    with pytest.raises(ValueError, match="corpus_removed"):
        tools_schema.document({"corpus_removed": {"arguments": {}, "result": {}, "is_error": False}})


def test_check_fails_on_a_stale_file_and_write_repairs_it(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "tools.json"
    out.write_text('{"tools": []}\n', encoding="utf-8")
    assert tools_schema.main(["--check", str(out)]) == 1
    assert "stale" in capsys.readouterr().err
    assert tools_schema.main(["--write", str(out)]) == 0
    assert tools_schema.main(["--check", str(out)]) == 0
