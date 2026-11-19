"""The explore half of the judge round: what is asked of `corpus_explore`, and what the recorder keeps.

`corpus_explore` groups repos with the Rust core, and the core is not in the build yet. The round therefore asks the
real server with a recording `explore_options` that returns no groups: retrieval, vectors and imports run for real, and
the recorder keeps what the core would be given (each kept repo's best score, vectors, imported packages and texts,
with its canonical id and its lineage, the one backer it counts as). `explore_replay` later runs any grouping over
those profiles with no model, and `explore_labels` writes the packets the judge labels from. The recorded *answers*
read `few_options` and are not scored; the replays are.
"""

import json
import re
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from engineering_corpus.server import ApproachProfile

EXPLORE = "engineering-corpus-explore"
DEFAULT_CONTROLS = Path("eval/bakeoff_noanswer.toml")
DEFAULT_PROFILES = Path("data/compare-judge/profiles")
_ID = re.compile(r"[a-z0-9][a-z0-9-]*")


def explore_request(problem_id: str, question: str) -> dict[str, object]:
    """Our map of the design space for the question, in every indexed repo."""
    return {"tool": EXPLORE, "query_id": problem_id, "form": "question", "args": {"question": question}}


def controls(path: Path = DEFAULT_CONTROLS) -> list[tuple[str, str]]:
    """The no-answer questions (id, text): questions the corpus cannot answer, which must come back as no match."""
    entries = tomllib.loads(path.read_text(encoding="utf-8"))["queries"]
    return [(e["id"], e["query"]) for e in entries]


@dataclass(frozen=True, slots=True)
class Recorded:
    """What the grouping was given for one problem: the kept repos, a profile and a lineage for each, in the same
    order. A lineage is the owner, or for a fork the owner of its origin: what makes two repos one backer."""

    problem: str
    names: tuple[str, ...]
    profiles: tuple[ApproachProfile, ...]
    lineages: tuple[str, ...]


def _check_id(problem_id: str) -> None:
    if not _ID.fullmatch(problem_id):
        raise ValueError(f"problem id {problem_id!r} is not a lowercase slug")


class ProfileRecorder:
    """An `explore_options` that keeps its input and answers with no groups. Ask `expect(problem)` before each request,
    so the profiles that arrive are filed under the problem that caused them."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._current: str | None = None

    def _path(self, problem_id: str) -> Path:
        _check_id(problem_id)
        return self._folder / f"{problem_id}.json"

    def expect(self, problem_id: str) -> None:
        """The next call is for `problem_id`; whatever an earlier run kept for it is dropped, so a problem that now
        reaches no grouping does not keep a stale file."""
        self._path(problem_id).unlink(missing_ok=True)
        self._current = problem_id

    def has(self, problem_id: str) -> bool:
        return self._path(problem_id).exists()

    def kept(self) -> list[str]:
        """The problems this folder holds profiles for."""
        return sorted(path.stem for path in self._folder.glob("*.json")) if self._folder.is_dir() else []

    def __call__(
        self, profiles: list[ApproachProfile], names: list[str], lineages: list[str]
    ) -> tuple[list[tuple[list[int], list[str], list[str]]], list[list[int]]]:
        if self._current is None:
            raise RuntimeError("profiles arrived before expect(problem) said which problem they are for")
        if not len(profiles) == len(names) == len(lineages):
            raise ValueError(f"{len(profiles)} profiles for {len(names)} repos and {len(lineages)} lineages")
        path = self._path(self._current)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "problem": self._current,
            "names": list(names),
            "lineages": list(lineages),
            "profiles": [
                {"relevance": score, "vectors": vectors, "packages": packages, "texts": texts}
                for score, vectors, packages, texts in profiles
            ],
        }
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return [], []


def _profile(path: Path, entry: Any) -> ApproachProfile:
    if not isinstance(entry, dict):
        raise ValueError(f"{path}: a profile is not an object")
    try:
        return (
            float(entry["relevance"]),
            [[float(x) for x in vector] for vector in entry["vectors"]],
            [str(name) for name in entry["packages"]],
            [str(text) for text in entry["texts"]],
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"{path}: a profile is malformed: {exc!r}") from exc


def load_recorded(folder: Path) -> dict[str, Recorded]:
    """Every problem's recorded profiles; an absent folder holds none, and a broken file is named."""
    found: dict[str, Recorded] = {}
    if not folder.is_dir():
        return found
    for path in sorted(folder.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"{path}: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError(f"{path}: expected an object")
        names, lineages, profiles = data.get("names"), data.get("lineages"), data.get("profiles")
        parts = (names, lineages, profiles)
        if not all(isinstance(part, list) for part in parts) or len({len(part) for part in parts}) != 1:
            raise ValueError(f"{path}: names, lineages and profiles must be lists of the same length")
        found[path.stem] = Recorded(
            path.stem,
            tuple(str(name) for name in names),
            tuple(_profile(path, entry) for entry in profiles),
            tuple(str(lineage) for lineage in lineages),
        )
    return found


def questions(found: Sequence[tuple[str, str]]) -> dict[str, str]:
    """Question text to problem id; two problems may not share a question, or a profile could not be filed."""
    by_question: dict[str, str] = {}
    for problem_id, question in found:
        if question in by_question:
            raise ValueError(f"{problem_id} and {by_question[question]} ask the same question")
        by_question[question] = problem_id
    return by_question


class Expecting:
    """The explore tool, told which problem each question is for before it is asked, so the recorder can file the
    profiles that the call causes. `problems` maps a question's text to its problem id (see `questions`)."""

    def __init__(self, inner: Any, recorder: ProfileRecorder, problems: Mapping[str, str]) -> None:
        self._inner = inner
        self._recorder = recorder
        self._problems = problems

    async def call(self, arguments: Mapping[str, object]) -> dict[str, object]:
        self._recorder.expect(self._problems[str(arguments["question"])])
        return await self._inner.call(arguments)
