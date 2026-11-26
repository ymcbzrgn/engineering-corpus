"""The frozen question set of the Engineering Corpus / GitMCP comparison (eval/tool-comparison/README.md).

The set is pre-registered: these tests fail if it changes silently (a changed question, keyword query or gold fact is a
deviation the results must list), and they check the shape the runner relies on.
"""

import hashlib
import json
import re
from pathlib import Path

import pytest

FOLDER = Path(__file__).resolve().parents[1] / "eval" / "tool-comparison"
QUESTIONS = FOLDER / "questions.json"
RESOLVED = FOLDER / "questions-resolved.json"
# The sha256 of questions.json at the freeze (2026-11-26). Changing the file on purpose means updating this digest
# in the same commit AND listing the change as a deviation in the results.
FROZEN_SHA256 = "f6088b7c275b854a9bd57213dc4b7789c92ca661e19cfa0f66303ea49612c044"


@pytest.fixture(scope="module")
def doc() -> dict:
    return json.loads(QUESTIONS.read_text(encoding="utf-8"))


def test_the_question_file_is_the_frozen_one() -> None:
    assert hashlib.sha256(QUESTIONS.read_bytes()).hexdigest() == FROZEN_SHA256


def test_status_says_frozen_and_the_set_has_four_pools_of_five(doc: dict) -> None:
    assert doc["status"].startswith("FROZEN")
    questions = doc["questions"]
    assert len(questions) == 20
    assert [q["pool"] for q in questions].count("A") == 5
    for pool in "ABCF":
        assert sum(1 for q in questions if q["pool"] == pool) == 5
    ids = [q["id"] for q in questions]
    assert len(set(ids)) == 20
    assert all(re.fullmatch(r"[ABCF][1-5]", i) for i in ids)


def test_every_question_has_text_keywords_and_gold(doc: dict) -> None:
    for q in doc["questions"]:
        assert q["question"].endswith("?"), q["id"]
        assert 1 <= len(q["keywords"].split()) <= 6, q["id"]
        assert "?" not in q["keywords"], q["id"]
        assert 1 <= len(q["must_have"]) <= 3, q["id"]
        for number, must in enumerate(q["must_have"], 1):
            assert must["id"] == f"{q['id']}.{number}"
            assert must["fact"]
            assert must["evidence"], must["id"]


def test_evidence_items_are_a_file_regex_or_a_release_quote(doc: dict) -> None:
    for q in doc["questions"]:
        for must in q["must_have"]:
            for item in must["evidence"]:
                if "release" in item:
                    assert set(item) == {"release", "tag", "quote"}, must["id"]
                    assert q["pool"] == "F", must["id"]
                else:
                    assert set(item) == {"repo", "path", "pattern"}, must["id"]
                    assert item["repo"].startswith("github.com/") and item["repo"] == item["repo"].lower(), must["id"]
                    re.compile(item["pattern"])


def test_scope_follows_the_pool(doc: dict) -> None:
    for q in doc["questions"]:
        if q["pool"] == "C":
            assert len(q["repos"]) >= 2 and "scope" not in q, q["id"]
        else:
            assert q["scope"] == {"repo": q["repos"][0]} and len(q["repos"]) == 1, q["id"]
        if q["pool"] == "F":
            assert re.fullmatch(r"2026-11-(0[6-9]|1\d|2[0-4])", q["changed_after_pin"]), q["id"]
        else:
            assert "changed_after_pin" not in q, q["id"]


def test_the_resolved_file_is_the_same_questions_with_lines() -> None:
    plain = json.loads(QUESTIONS.read_text(encoding="utf-8"))["questions"]
    resolved = json.loads(RESOLVED.read_text(encoding="utf-8"))["questions"]
    assert [q["id"] for q in plain] == [q["id"] for q in resolved]
    for p, r in zip(plain, resolved, strict=True):
        assert p["question"] == r["question"] and p["keywords"] == r["keywords"], p["id"]
        for pm, rm in zip(p["must_have"], r["must_have"], strict=True):
            assert pm["fact"] == rm["fact"], pm["id"]
            for item in rm["evidence"]:
                if "release" in item:
                    assert re.fullmatch(r"2026-11-\d\d", item["published"]), rm["id"]
                else:
                    assert re.fullmatch(r"[0-9a-f]{40}", item["commit"]), rm["id"]
                    assert item["lines"] >= 1 and item["head_lines"] >= 1, rm["id"]
                    assert item["lines"] in item["all_lines"], rm["id"]
