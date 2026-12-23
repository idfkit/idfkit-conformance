#!/usr/bin/env python3
"""The Python conformance runner: six shipping assertions against one exit contract.

Run it from the root of this repository, pointing ``--library`` at a checkout of the Python
library. The flag takes a **path**, never a language word, because the runner file already fixes
the language: ``run.py`` drives Python and ``run.mjs`` drives JavaScript.

    python runners/run.py --library /path/to/idfkit
    python runners/run.py --library /path/to/idfkit --case naming-blank-vs-absent
    python runners/run.py --library /path/to/idfkit --tag extensible

What it checks, per case, in this order:

1. ``parse-outcome``  the input parses, or fails to parse, exactly as ``case.toml`` declares.
2. ``epjson``         the library's canonical epJSON equals the committed ``expected.epJSON``.
3. ``round-trip``     re-parsing the library's own IDF output deep-equals the original document.
4. ``diagnostics``    the parse findings the library reports equal ``expected.diag.json``, compared
                      as an unordered multiset of ``(code, line, typeName)`` and never on message text.
5. ``validation``     the library's validation findings equal ``expected.validation.json``.
6. ``introspection``  the library's type descriptions equal ``expected.introspection.json``.
7. ``docs-url``       the library's documentation addresses equal ``expected.docs-url.json``.
8. ``type-lookup``   naming an object type through the library's own collection accessor returns
                      what ``expected.type-lookup.json`` says, for canonical, mis-cased and unknown
                      names alike, and leaves the document unchanged.
9. ``preserved-text`` a preserving read, the case's operations, and a write reproduce the input byte
                      for byte outside the objects the operations touched.
10. ``post-operation-epjson`` after the case's operations, the library's canonical epJSON equals
                      ``expected.after.epJSON``, which ``ConvertInputFormat`` generated from the
                      case's committed ``after.idf``. An ``update`` declared ``refused`` must be
                      refused with an error that names each entry of its ``refused`` list on a line
                      ``  - <entry>:``, and one declared ``applied`` must not be refused; either
                      mismatch fails the case and names the operation.

Assertions 5 to 7 have no oracle behind them: ``ConvertInputFormat`` converts a file, and does not
validate one, describe a type, or build a documentation address. What rules them is written down
instead, in ``validate.md`` for assertion 5 and in the epJSON schema itself for assertions 6 and 7,
so a Tier 1 failure is read against that rule before it is read as a port bug. Their expectations
are also serialized in the corpus's own snake_case vocabulary rather than either library's, which
is why this file spells out every key it emits instead of handing a library object to the
comparator: ``tools/seed_tier1.py`` writes the same shapes, and the two must not drift.

Assertion 3 is the only place IDF field order is compared, which is rule 4 of ``compare.md``. That
rule is a constraint on what this runner hands to the comparator rather than on the comparator
itself: :func:`document_snapshot` puts each object's field sequence in a JSON **array**, because
rule 7 makes every array ordered and compared index by index. Flattening the sequence into an
object would throw the order away before the comparator ever saw it, and nothing else in the suite
catches a round trip that emits the right values in the wrong slots.

The snapshot shape, so a reader of a failure path can decode it:

    {"<ObjectType>": [{"name": "<object name>",
                       "fields": [{"name": "<field>", "value": <value>}, ...]}, ...]}

so ``/Zone/0/fields/4/name`` is the name of the fifth field of the first ``Zone``, and
``/Zone/0/fields/4/value`` is its value. A field that moved shows up as a ``value`` difference on
the ``name`` path, which is what a positional bug looks like.

Three behaviours that are requirements rather than conveniences:

* **Outstanding exceptions are printed in the normal output**, never behind a verbose flag. A
  silent allowlist is how a temporary exception becomes permanent, so every entry in
  ``known-divergence.toml`` that is still failing is listed with its issue link on every run.
* **A stale exception fails the run.** An entry whose case now passes exits 1 and says to remove
  it, because a stale exception is removed by the change that fixes the bug.
* **An empty corpus is a clean pass**, not a crash. ``cases/`` is populated by curation from a
  bootstrap sweep, and the runner must be usable, and testable, before that lands. No case id
  appears anywhere in this file.

Exit codes: 0 when everything is green or every failure is allowlisted, 1 for any blocking
failure, stale entry, or corpus fault, and 2 when the run could not start at all, for instance
because ``--library`` names no importable checkout.

Python version: 3.10 or newer, matching ``model.py``.
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Final

RUNNERS_DIR: Final = Path(__file__).resolve().parent
REPO_ROOT: Final = RUNNERS_DIR.parent

# ``compare`` and ``model`` are siblings of this file, not an installed package. Put their
# directory on the path before importing them, exactly as ``compare.py`` documents. This runs in a
# spawned worker too, which re-imports this module under ``__mp_main__``.
if str(RUNNERS_DIR) not in sys.path:
    sys.path.insert(0, str(RUNNERS_DIR))

from compare import (  # noqa: E402
    AssertionReport,
    Comparison,
    TextComparison,
    compare_documents,
    compare_epjson,
    compare_outcome,
    compare_preserved_text,
    compare_unordered,
    compare_values,
    json_pointer,
)
from model import (  # noqa: E402
    CASES_DIR,
    CORPUS_LEVEL_PATTERN,
    DIVERGENCE_FILE,
    EXPECTED_AFTER_EPJSON,
    EXPECTED_DOCS_URL,
    EXPECTED_EPJSON,
    EXPECTED_DIAGNOSTICS,
    EXPECTED_INTROSPECTION,
    EXPECTED_TYPE_LOOKUP,
    EXPECTED_VALIDATION,
    MANIFEST_FILE,
    Assertion,
    Corpus,
    CorpusError,
    Divergence,
    FieldValue,
    InputFile,
    Library,
    Manifest,
    Operation,
    OperationKind,
    OperationOutcome,
    ParseOutcome,
    Tag,
    Truth,
    WriterOptions,
    load_corpus,
    load_manifest,
)

__all__ = [
    "AssertionOutcome",
    "CaseJob",
    "CaseOutcome",
    "Level",
    "LibraryUnderTest",
    "RunReport",
    "RunnerError",
    "Status",
    "build_jobs",
    "detect_level",
    "document_snapshot",
    "import_library",
    "main",
    "run_case",
]

# This file drives the Python library and only the Python library. ``run.mjs`` is its mirror.
LIBRARY: Final = Library.PYTHON

# Rule 6 of compare.md. The library decides how to decode an IDF, so no read names an encoding; the
# IDF this runner writes is UTF-8, the encoding EnergyPlus requires. ``run.mjs`` still decodes
# latin-1 itself, until idfkit-js#11 is settled.
WRITTEN_IDF_ENCODING: Final = "utf-8"

# The assertion order used in every report, independent of the order a case.toml happens to list.
ASSERTION_ORDER: Final = (
    Assertion.PARSE_OUTCOME,
    Assertion.EPJSON,
    Assertion.ROUND_TRIP,
    Assertion.DIAGNOSTICS,
    Assertion.VALIDATION,
    Assertion.INTROSPECTION,
    Assertion.DOCS_URL,
    Assertion.TYPE_LOOKUP,
    Assertion.PRESERVED_TEXT,
    Assertion.POST_OPERATION_EPJSON,
)

# The members of one field description, in the order ``compare.md`` writes them. Spelled out here
# rather than read off the library object because the corpus vocabulary is snake_case and belongs
# to neither library: Python's attributes already read this way and TypeScript's are camelCase, so
# a file written from whichever object happened to be handed over would be a transcript of that
# library. Naming the keys also makes rule 3 do its work, since a key the library stopped
# populating is then a ``missing`` difference rather than a silently shorter description.
# ``tools/seed_tier1.py`` holds the same tuple, and the two must agree or the runner and the
# seeder disagree about what the corpus records.
INTROSPECTION_FIELD_KEYS: Final = (
    "name",
    "field_type",
    "required",
    "default",
    "units",
    "enum_values",
    "minimum",
    "maximum",
    "exclusive_minimum",
    "exclusive_maximum",
    "note",
    "is_reference",
    "object_list",
)

DEFAULT_DIFFERENCE_LIMIT: Final = 20
MAX_POOL_WORKERS: Final = 8
POOL_THRESHOLD: Final = 8  # Below this many cases a pool costs more than it saves.

EXIT_OK: Final = 0
EXIT_FAILED: Final = 1
EXIT_UNUSABLE: Final = 2


class RunnerError(Exception):
    """The run cannot start: a bad flag, or a ``--library`` path with nothing importable in it."""


class Status(str, Enum):
    """What one assertion did.

    ``FAILED`` is the only status the exception register can accept. ``ERRORED`` means the runner
    could not evaluate the assertion at all, which is a corpus or environment problem rather than a
    library disagreement, so it always blocks and is never allowlistable.
    """

    PASSED = "pass"
    FAILED = "fail"
    SKIPPED = "skip"
    ERRORED = "error"


# ---------------------------------------------------------------------------
# The shapes carried through the run
# ---------------------------------------------------------------------------
#
# None of these use ``slots=True``. They cross a process boundary when ``--jobs`` opens a pool, and
# a frozen slotted dataclass does not pickle on every interpreter this runner supports.


@dataclass(frozen=True)
class LibraryUnderTest:
    """The checkout ``--library`` named, once it has been imported out of that path."""

    root: Path
    import_root: Path
    module_file: Path
    version: str

    def describe(self) -> str:
        """One line for the header: which implementation, which build, and where it came from."""
        return f"{LIBRARY.value}, idfkit {self.version} from {self.module_file}"


@dataclass(frozen=True)
class Level:
    """The corpus level this run is reporting against, and where the value came from."""

    value: str | None
    source: str

    def describe(self) -> str:
        """One line for the header. An unpinned corpus says so rather than inventing a level."""
        if self.value is None:
            return f"unpinned ({self.source})"
        return f"{self.value} ({self.source})"


@dataclass(frozen=True)
class CaseJob:
    """Everything one case needs, flattened so a worker process needs no corpus of its own."""

    case_id: str
    case_dir: Path
    input_file: InputFile
    expected_parse_outcome: ParseOutcome
    truth: Truth
    assertions: tuple[Assertion, ...]
    writer_options: WriterOptions | None = None
    operations: tuple[Operation, ...] = ()

    @property
    def input_path(self) -> Path:
        """The case input, whose extension decides which reader the runner dispatches to."""
        return self.case_dir / self.input_file.value

    @property
    def expected_epjson_path(self) -> Path:
        """The committed expectation. Present only when ``truth = oracle``."""
        return self.case_dir / EXPECTED_EPJSON

    @property
    def expected_after_epjson_path(self) -> Path:
        """The committed expectation after the operations. Present when the case declares assertion 10."""
        return self.case_dir / EXPECTED_AFTER_EPJSON


@dataclass(frozen=True)
class AssertionOutcome:
    """One assertion's verdict for one case, with everything the exit contract has to print.

    ``lines`` is the finished printable block. For a failed comparison it comes straight from
    :meth:`compare.AssertionReport.render`, which is the exit contract's own layout, so this runner
    never writes a second rendering of it. ``reason`` is the one-line summary the digest views use,
    and ``first_difference`` is the single most informative line, quoted beside an accepted
    exception so a reader sees what the library does today without scrolling.

    Everything is rendered in the worker, which keeps every value that crosses a process boundary a
    plain string.
    """

    case_id: str
    assertion: Assertion
    status: Status
    reason: str = ""
    lines: tuple[str, ...] = ()
    first_difference: str = ""

    @property
    def blocks(self) -> bool:
        """Whether this outcome fails the run unless the register accepts it."""
        return self.status in (Status.FAILED, Status.ERRORED)

    def render(self) -> tuple[str, ...]:
        """The report block for this outcome."""
        return self.lines or (_head(self.case_id, self.assertion, self.reason),)


@dataclass(frozen=True)
class CaseOutcome:
    """Every assertion a case declared, plus what the case cost."""

    case_id: str
    seconds: float
    outcomes: tuple[AssertionOutcome, ...] = ()

    def outcome_for(self, assertion: Assertion) -> AssertionOutcome | None:
        """This case's verdict on one assertion, or ``None`` when the case never declared it."""
        for outcome in self.outcomes:
            if outcome.assertion is assertion:
                return outcome
        return None


@dataclass
class RunReport:
    """What the run found, sorted into the buckets the exit contract distinguishes.

    Mutable on purpose: it is filled in as results arrive, then read once to print and once to
    decide the exit code.
    """

    library: LibraryUnderTest
    level: Level
    corpus_root: Path
    register_note: str
    selected: int
    total: int
    cases: list[CaseOutcome] = field(default_factory=list)
    blocking: list[AssertionOutcome] = field(default_factory=list)
    outstanding: list[tuple[Divergence, AssertionOutcome]] = field(default_factory=list)
    stale: list[Divergence] = field(default_factory=list)
    unexercisable: list[tuple[Divergence, str]] = field(default_factory=list)
    deferred_exceptions: list[Divergence] = field(default_factory=list)
    unselected_exceptions: int = 0
    seconds: float = 0.0

    def counts(self) -> dict[Status, int]:
        """How many assertions landed in each status, across every case that ran."""
        tally = dict.fromkeys(Status, 0)
        for case in self.cases:
            for outcome in case.outcomes:
                tally[outcome.status] += 1
        return tally

    @property
    def assertion_count(self) -> int:
        """How many assertions ran, which is not the case count: a case declares several."""
        return sum(len(case.outcomes) for case in self.cases)

    @property
    def green(self) -> bool:
        """Whether the run passes: nothing blocking, nothing stale, no corpus fault."""
        return not (self.blocking or self.stale or self.unexercisable)


# ---------------------------------------------------------------------------
# Importing the library out of the path ``--library`` named
# ---------------------------------------------------------------------------


def import_library(root: Path) -> LibraryUnderTest:
    """Import ``idfkit`` out of the checkout at ``root``, never from site-packages.

    The suite tests a checkout, so an installed copy shadowing it would silently test the wrong
    build. The import is verified to have come from under ``root``, and a mismatch is an error
    rather than a warning.
    """
    root = root.expanduser().resolve()
    if not root.is_dir():
        raise RunnerError(f"--library {root} is not a directory")

    candidates = [root / "src", root]
    if root.name == "idfkit" and (root / "__init__.py").is_file():
        candidates.append(root.parent)
    import_root = next((c for c in candidates if (c / "idfkit" / "__init__.py").is_file()), None)
    if import_root is None:
        raise RunnerError(
            f"no importable 'idfkit' package under {root}. Looked for "
            f"{', '.join(str(c / 'idfkit' / '__init__.py') for c in candidates)}. "
            f"run.py drives the Python library; use 'node runners/run.mjs --library <path>' for idfkit-js"
        )

    text = str(import_root)
    if sys.path[:1] != [text]:
        while text in sys.path:
            sys.path.remove(text)
        sys.path.insert(0, text)
    # A previously imported idfkit from somewhere else would win over the path entry.
    for name in [name for name in sys.modules if name == "idfkit" or name.startswith("idfkit.")]:
        module_file = getattr(sys.modules[name], "__file__", None)
        if module_file is None or import_root not in Path(module_file).resolve().parents:
            del sys.modules[name]

    module = importlib.import_module("idfkit")
    module_file = getattr(module, "__file__", None)
    if module_file is None:
        raise RunnerError(f"imported 'idfkit' has no __file__, so it cannot be traced back to {root}")
    resolved = Path(module_file).resolve()
    if import_root not in resolved.parents:
        raise RunnerError(
            f"imported 'idfkit' from {resolved}, which is not under {import_root}. "
            f"An installed copy is shadowing the checkout, so the run would test the wrong build"
        )
    return LibraryUnderTest(
        root=root,
        import_root=import_root,
        module_file=resolved,
        version=str(getattr(module, "__version__", "unknown")),
    )


# ---------------------------------------------------------------------------
# The level: an explicit flag, else the repository's git tag, else the manifest
# ---------------------------------------------------------------------------


def detect_level(root: Path, manifest: Manifest, explicit: str | None) -> Level:
    """Resolve the corpus level. A level is an immutable git tag of the form ``conformance-YYYY.N``."""
    if explicit is not None:
        if not CORPUS_LEVEL_PATTERN.match(explicit):
            raise RunnerError(f"--level must match conformance-YYYY.N, got {explicit!r}")
        return Level(explicit, "--level")

    exact = _git_tag(root, exact=True)
    if exact is not None:
        return Level(exact, "git tag")
    nearest = _git_tag(root, exact=False)
    if nearest is not None:
        return Level(nearest, "nearest git tag, HEAD is ahead of it")
    if manifest.corpus_level is not None:
        return Level(manifest.corpus_level, "manifest.json")
    return Level(None, "no conformance-* git tag, and manifest.json sets corpus_level to null")


def _git_tag(root: Path, *, exact: bool) -> str | None:
    """The level tag on HEAD, or the most recent one, or ``None``. Never raises."""
    command = ["git", "-C", str(root), "describe", "--tags", "--match", "conformance-*"]
    command.append("--exact-match" if exact else "--abbrev=0")
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    tag = completed.stdout.strip()
    return tag if CORPUS_LEVEL_PATTERN.match(tag) else None


# ---------------------------------------------------------------------------
# Selecting cases
# ---------------------------------------------------------------------------


def build_jobs(corpus: Corpus, case_ids: Sequence[str], tags: Sequence[Tag]) -> tuple[CaseJob, ...]:
    """The cases to run, in manifest order, narrowed by ``--case`` and ``--tag``.

    Both filters may be repeated. Given both, a case must match an id **and** carry a tag, so
    ``--case x --tag numeric`` asks whether that one case pins that hazard.

    A filter that selects nothing raises, which exits 2, symmetric with an unknown ``--case`` id
    and an unknown ``--tag`` value. A selection matching no case runs no assertion and would
    otherwise report a green PASS proving nothing, and a green gate that proves nothing is worse
    than a red one: wiring one into CI is exactly the mistake this refusal prevents. An empty
    corpus is a different thing, and stays a clean pass with its own message, because ``cases/`` is
    populated by curation and the runner must be usable before that lands.
    """
    known = {entry.id for entry in corpus.manifest.entries()}
    unknown = [case_id for case_id in case_ids if case_id not in known]
    if unknown:
        raise RunnerError(
            f"--case named {', '.join(repr(case_id) for case_id in unknown)}, which is not in the manifest. "
            f"The corpus holds {len(known)} case(s)"
        )

    wanted_ids = set(case_ids)
    wanted_tags = set(tags)
    jobs: list[CaseJob] = []
    for entry in corpus.manifest.entries():
        if wanted_ids and entry.id not in wanted_ids:
            continue
        if wanted_tags and not wanted_tags.intersection(entry.tags):
            continue
        jobs.append(
            CaseJob(
                case_id=entry.id,
                case_dir=corpus.case_dir(entry.id),
                input_file=entry.input,
                expected_parse_outcome=entry.parse_outcome,
                truth=entry.truth,
                assertions=tuple(a for a in ASSERTION_ORDER if a in entry.assertions),
                writer_options=entry.writer_options,
                operations=entry.operations,
            )
        )

    if not jobs and (case_ids or tags):
        given = ", ".join(
            (*(f"--case {case_id}" for case_id in case_ids), *(f"--tag {tag.value}" for tag in tags)),
        )
        raise RunnerError(
            f"{given} matched no case, so nothing would run and the result would be a green PASS that "
            f"checked nothing. The corpus holds {len(known)} case(s). Widen the selection, or drop the "
            f"filter that no case satisfies"
        )
    return tuple(jobs)


# ---------------------------------------------------------------------------
# The shipping assertions
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Parse:
    """What reading the input did: the outcome, the document if there is one, and the error if not."""

    outcome: ParseOutcome
    document: Any = None
    error: str = ""
    #: The findings that STOPPED the read, from the error that reported them. Empty on success,
    #: because a read that succeeded had none by definition.
    diagnostics: tuple[Any, ...] = ()


def _parse_input(job: CaseJob) -> _Parse:
    """Read the case input with the reader its extension dispatches to. A crash here is a finding."""
    import idfkit

    try:
        if job.input_file is InputFile.IDF:
            document = idfkit.parse_idf(job.input_path)
        else:
            document = idfkit.parse_epjson(job.input_path)
    except Exception as error:  # any failure to read is the observed outcome, not a crash
        # `IDFParseError` carries every finding that stopped the parse. Any other exception carries
        # none, and an empty tuple is the honest answer rather than one synthesised from the text.
        carried = tuple(getattr(error, "diagnostics", ()) or ())
        return _Parse(ParseOutcome.FAILURE, None, f"{type(error).__name__}: {error}", carried)
    return _Parse(ParseOutcome.SUCCESS, document)


def document_snapshot(document: Any) -> dict[str, Any]:
    """A JSON-safe view of a parsed document in which the field sequence is an array.

    Rule 4 of ``compare.md`` compares IDF field order in assertion 3 and nowhere else, and rule 7
    makes arrays ordered. Putting each object's fields in an array is therefore what makes the
    order observable to the comparator, including trailing unset fields and the boundaries of
    extensible groups: an extensible wrapper is a field whose value is a list, and that list stays
    ordered too.
    """
    snapshot: dict[str, Any] = {}
    for obj_type, collection in document.items():
        snapshot[obj_type] = [
            {
                "name": obj.name,
                "fields": [{"name": key, "value": _jsonable(value)} for key, value in obj.data.items()],
            }
            for obj in collection
        ]
    return snapshot


def _jsonable(value: Any) -> Any:
    """Pass a parsed field value through unchanged, or fail loudly on a type JSON cannot carry.

    Never coerce. A silent ``str()`` here would turn a library returning the wrong type into a
    passing case, which is the one outcome the suite exists to prevent.
    """
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Mapping):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    raise RunnerError(f"field value of type {type(value).__name__!r} is not a JSON value: {value!r}")


def _writer_kwargs(options: WriterOptions | None) -> dict[str, Any]:
    """Map the corpus's language-neutral controls onto this library's writer arguments.

    Written out control by control rather than passed through, because the two writers spell the
    same thing differently and a pass-through would silently accept a name only one of them has.
    A control the case does not set is not passed at all, so the writer's own default applies.
    """
    if options is None or options.is_default:
        return {}

    kwargs: dict[str, Any] = {}
    # `comments` and `compressed` are both `output_type` here, where the other language has two
    # independent options. Compressed wins when both are asked for: it has no comments by
    # definition, so the narrower request is unambiguous.
    if options.compressed:
        kwargs["output_type"] = "compressed"
    elif options.comments is False:
        kwargs["output_type"] = "nocomment"

    if options.indent is not None:
        kwargs["indent"] = options.indent
    if options.comment_column is not None:
        kwargs["comment_column"] = options.comment_column
    if options.ordering is not None:
        kwargs["ordering"] = options.ordering
    return kwargs


def _round_trip_snapshot(document: Any, options: WriterOptions | None = None) -> dict[str, Any]:
    """Write the document as IDF, read it back, and snapshot the result.

    Rule 6: the IDF is written as UTF-8, never at a platform default, and the library decodes it.
    ``preserve_formatting=False`` is explicit because the lossless path echoes the source text back,
    which would make the assertion trivially true and test nothing.

    FR-019: when the case declares writer controls, the document is written UNDER them and read back
    without them. What survives is compared over parsed values, never over text: the two writers
    differ on defaults that no control removes, so a textual comparison would fail for reasons that
    have nothing to do with the control being exercised.
    """
    import idfkit

    text = idfkit.write_idf(document, preserve_formatting=False, **_writer_kwargs(options))
    with tempfile.TemporaryDirectory(prefix="idfkit-conformance-") as scratch:
        path = Path(scratch) / "round-trip.idf"
        path.write_text(text, encoding=WRITTEN_IDF_ENCODING)
        reparsed = idfkit.parse_idf(path)
    return document_snapshot(reparsed)


def run_case(job: CaseJob, limit: int) -> CaseOutcome:
    """Run every assertion the case declares, in :data:`ASSERTION_ORDER`, and never raise."""
    started = time.perf_counter()
    parse = _parse_input(job)
    outcomes: list[AssertionOutcome] = []
    for assertion in job.assertions:
        try:
            outcomes.append(_run_assertion(job, assertion, parse, limit))
        except Exception as error:  # a runner crash is reported against the case, not propagated
            outcomes.append(
                _errored(
                    job.case_id,
                    assertion,
                    f"the runner could not evaluate this assertion: {type(error).__name__}: {error}",
                )
            )
    return CaseOutcome(case_id=job.case_id, seconds=time.perf_counter() - started, outcomes=tuple(outcomes))


def _run_assertion(job: CaseJob, assertion: Assertion, parse: _Parse, limit: int) -> AssertionOutcome:
    """Dispatch one assertion. Assertion 4 runs before the document guard: a read that failed still
    has findings to compare, and they are the whole point of the case."""
    if assertion is Assertion.DIAGNOSTICS:
        return _assert_diagnostics(job, parse, limit)
    if assertion is Assertion.PARSE_OUTCOME:
        return _assert_parse_outcome(job, parse, limit)
    if parse.document is None:
        return _no_document(job, assertion, parse)
    if assertion is Assertion.EPJSON:
        return _assert_epjson(job, parse.document, limit)
    if assertion is Assertion.ROUND_TRIP:
        return _assert_round_trip(job, parse.document, limit)
    if assertion is Assertion.VALIDATION:
        return _assert_validation(job, parse.document, limit)
    if assertion is Assertion.INTROSPECTION:
        return _assert_introspection(job, parse.document, limit)
    if assertion is Assertion.DOCS_URL:
        return _assert_docs_url(job, parse.document, limit)
    if assertion is Assertion.TYPE_LOOKUP:
        return _assert_type_lookup(job, parse.document, limit)
    if assertion is Assertion.PRESERVED_TEXT:
        return _assert_preserved_text(job, limit)
    if assertion is Assertion.POST_OPERATION_EPJSON:
        return _assert_post_operation_epjson(job, limit)
    # A further assertion added to model.py without a runner change lands here. Saying so beats
    # falling through to whichever branch happened to be last.
    return _errored(job.case_id, assertion, f"this runner has no implementation for {assertion.value!r}")


def _errored(case_id: str, assertion: Assertion, reason: str) -> AssertionOutcome:
    """An assertion the runner could not evaluate. Always blocking, never allowlistable."""
    return AssertionOutcome(case_id, assertion, Status.ERRORED, reason, first_difference=reason)


def _head(case_id: str, assertion: Assertion, reason: str) -> str:
    """The first line of every report block, matching ``compare.AssertionReport``'s own head."""
    return f"{case_id}: {LIBRARY.value}: {assertion.value}: {reason}"


def _block(case_id: str, assertion: Assertion, reason: str, detail: Sequence[str] = ()) -> tuple[str, ...]:
    """A report block for an outcome no comparison produced: a head, then indented detail."""
    return (_head(case_id, assertion, reason), *(f"  {line}" for line in detail))


def _no_document(job: CaseJob, assertion: Assertion, parse: _Parse) -> AssertionOutcome:
    """What to say about assertion 2 or 3 when the input never parsed.

    A case that declares failure and fails has nothing left to compare, and saying so is honest. A
    case that declares success and failed has genuinely not satisfied the assertion, so it fails
    here as well as on assertion 1: the register keys on case, library and assertion, so each is
    accepted or blocked on its own terms.
    """
    if job.expected_parse_outcome is ParseOutcome.FAILURE:
        return AssertionOutcome(
            job.case_id,
            assertion,
            Status.SKIPPED,
            f"the input is declared to fail parsing, so there is no document to compare. "
            f"Drop this assertion from {job.case_id}/case.toml if it was not meant to apply",
        )
    reason = "the input did not parse, so the library produced nothing to compare"
    return AssertionOutcome(
        job.case_id,
        assertion,
        Status.FAILED,
        reason,
        _block(job.case_id, assertion, reason, (parse.error,)),
        parse.error,
    )


def _assert_parse_outcome(job: CaseJob, parse: _Parse, limit: int) -> AssertionOutcome:
    """Assertion 1: the observed outcome against the declared one."""
    comparison = compare_outcome(parse.outcome, job.expected_parse_outcome)
    extra = (f"parse error: {parse.error}",) if parse.error else ()
    return _from_comparison(job.case_id, Assertion.PARSE_OUTCOME, comparison, limit, extra)


def _assert_epjson(job: CaseJob, document: Any, limit: int) -> AssertionOutcome:
    """Assertion 2: canonical epJSON against the committed expectation.

    ``truth = convention`` forbids an expectation file, so a convention case declaring this
    assertion has nothing to be compared against. That is a corpus fault, reported as an error
    rather than passed over, because an assertion nobody can evaluate reads as a green tick.
    """
    if job.truth is not Truth.ORACLE:
        return _errored(
            job.case_id,
            Assertion.EPJSON,
            f"the case sits in the convention section, which forbids {EXPECTED_EPJSON}, so there is no "
            f"expectation to compare. Move the case to the oracle section or drop the 'epjson' assertion",
        )
    if not job.expected_epjson_path.is_file():
        return _errored(
            job.case_id,
            Assertion.EPJSON,
            f"{EXPECTED_EPJSON} is missing while truth = oracle. Generate it with tools/regenerate.sh and commit it",
        )

    import idfkit

    produced = json.loads(idfkit.write_epjson(document, preserve_formatting=False))
    expected = json.loads(job.expected_epjson_path.read_text(encoding="utf-8"))
    return _from_comparison(job.case_id, Assertion.EPJSON, compare_epjson(produced, expected), limit)


def _assert_round_trip(job: CaseJob, document: Any, limit: int) -> AssertionOutcome:
    """Assertion 3: re-parsing the library's own IDF output against the original document."""
    original = document_snapshot(document)
    reparsed = _round_trip_snapshot(document, job.writer_options)
    return _from_comparison(job.case_id, Assertion.ROUND_TRIP, compare_documents(reparsed, original), limit)


@dataclass(frozen=True)
class _Preserved:
    """One preserving round trip: the text handed over, the text written back, and the extents.

    The extents are the objects a case's operations touched, on their own side. They are empty for
    a read-only case, which is every case that declares no operations, and is 46 of the 50 carrying
    this assertion.
    """

    source: str
    written: str
    source_excluded: tuple[tuple[int, int], ...] = ()
    written_excluded: tuple[tuple[int, int], ...] = ()


def _assert_preserved_text(job: CaseJob, limit: int) -> AssertionOutcome:
    """Assertion 9: the library's preserving write of a text against that same text, byte for byte.

    Declaring this assertion asserts the property over EVERY source text the case supplies (FR-024),
    which is the case input always and, for an oracle case, its committed ``expected.epJSON`` read
    as an object-notation input as well. Those 37 files carry a third tool's formatting rather than
    either library's, which is exactly the kind of sample this claim needs, and reading them here
    does not change what they mean as the expectation for assertion 2.

    This assertion does its own read, deliberately. Every other assertion shares the run's one parse,
    which is a plain read; this one is about what a PRESERVING read retains, so a shared plain read
    would test nothing.
    """
    texts: list[tuple[str, Path]] = [("input", job.input_path)]
    if job.truth is Truth.ORACLE and job.expected_epjson_path.is_file():
        texts.append(("expected.epJSON", job.expected_epjson_path))

    for label, path in texts:
        outcome = _preserved_text_of(job, label, path, limit)
        if outcome.status is not Status.PASSED:
            return outcome
    return AssertionOutcome(job.case_id, Assertion.PRESERVED_TEXT, Status.PASSED)


def _preserved_text_of(job: CaseJob, label: str, path: Path, limit: int) -> AssertionOutcome:
    """One text: read it preserving, apply the case's operations, write, compare bytes."""
    try:
        preserved = _preserving_round_trip(job, path)
    except _OutcomeMismatch as error:
        return _mismatched(job, Assertion.PRESERVED_TEXT, f"{label}: {error}")
    except _ExtentUnknown as error:
        # Never a pass. A runner that cannot say where a touched object sits cannot say which bytes
        # the assertion excludes, so it has no verdict to give.
        return _errored(job.case_id, Assertion.PRESERVED_TEXT, f"{label}: {error}")
    except Exception as error:
        return _errored(
            job.case_id,
            Assertion.PRESERVED_TEXT,
            f"{label}: the preserving round trip raised {type(error).__name__}: {error}",
        )

    comparison = compare_preserved_text(
        preserved.written,
        preserved.source,
        left_excluded=preserved.written_excluded,
        right_excluded=preserved.source_excluded,
    )
    extra = (f"comparing the write of {label} against {label} itself",)
    return _from_comparison(job.case_id, Assertion.PRESERVED_TEXT, comparison, limit, extra)


class _ExtentUnknown(RunnerError):
    """The runner could not place a touched object's text on one side or the other."""


class _OutcomeMismatch(RunnerError):
    """An ``update`` the case declares applied was refused, or one it declares refused was applied.

    A finding about the library rather than a fault of the runner, so it is reported as a failure,
    which ``known-divergence.toml`` may accept while a library is catching up, and never as an error.
    """


def _mismatched(job: CaseJob, assertion: Assertion, reason: str) -> AssertionOutcome:
    """The failure for an :class:`_OutcomeMismatch`, which names the operation that disagreed."""
    return AssertionOutcome(job.case_id, assertion, Status.FAILED, reason, _block(job.case_id, assertion, reason), reason)


def _assert_post_operation_epjson(job: CaseJob, limit: int) -> AssertionOutcome:
    """Assertion 10: canonical epJSON after the case's operations against ``expected.after.epJSON``.

    This assertion does its own read, as assertion 9 does, because applying operations changes the
    document and every other assertion shares the run's one parse. The expectation is produced by
    ``ConvertInputFormat`` from the case's committed ``after.idf``, whatever section the case sits in.
    """
    if not job.expected_after_epjson_path.is_file():
        return _errored(
            job.case_id,
            Assertion.POST_OPERATION_EPJSON,
            f"{EXPECTED_AFTER_EPJSON} is missing while the case declares 'post-operation-epjson'. Generate it "
            f"from after.idf with tools/regenerate.sh and commit it",
        )

    import idfkit

    if job.input_file is InputFile.IDF:
        document = idfkit.parse_idf(job.input_path)
    else:
        document = idfkit.parse_epjson(job.input_path)
    try:
        _apply_operations(document, job.operations)
    except _OutcomeMismatch as error:
        return _mismatched(job, Assertion.POST_OPERATION_EPJSON, str(error))
    produced = json.loads(idfkit.write_epjson(document, preserve_formatting=False))
    expected = json.loads(job.expected_after_epjson_path.read_text(encoding="utf-8"))
    return _from_comparison(job.case_id, Assertion.POST_OPERATION_EPJSON, compare_epjson(produced, expected), limit)


def _source_encoding(path: Path) -> str:
    """The encoding the text of an IDF is compared in: UTF-8, or latin-1 when it is not valid UTF-8.

    Decided from the bytes rather than asked of the library, so that a library that decodes the file
    otherwise shows a difference. Latin-1 fails on no byte sequence, so no input crashes the runner.
    """
    try:
        path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return "latin-1"
    return "utf-8"


def _preserving_round_trip(job: CaseJob, path: Path) -> _Preserved:
    """Read ``path`` with preservation, apply the case's operations, and write it back.

    The object notation preserves on all-or-nothing terms in both languages, so a case declaring
    operations over one has no per-object extents to exclude and no meaningful narrowing. The
    corpus has no such case, and one appearing is a corpus fault rather than something to guess at.
    """
    import idfkit

    # `newline=""` is not optional. Text mode translates CRLF to LF on the way in, so a source read
    # without it comes back as a file the case does not contain, and the three line-ending cases
    # would report a difference in the runner's own reading rather than in the library's writing.
    encoding = _source_encoding(path) if path.suffix == ".idf" else "utf-8"
    with path.open("r", encoding=encoding, newline="") as handle:
        source = handle.read()

    if path.suffix != ".idf":
        if job.operations:
            raise _ExtentUnknown(
                "the case declares operations over an object-notation text, which preserves on "
                "all-or-nothing terms and has no per-object extent to exclude"
            )
        document = idfkit.parse_epjson(path, preserve_formatting=True)
        return _Preserved(source=source, written=idfkit.write_epjson(document))

    document = idfkit.parse_idf(path, preserve_formatting=True)
    source_spans = _cst_spans(document)
    _apply_operations(document, job.operations)
    written = idfkit.write_idf(document)
    if not job.operations:
        return _Preserved(source=source, written=written)

    written_spans = _written_spans(document, written)
    # A removal takes the object's node out of the syntax tree altogether, so a removed object is
    # not a node the written walk can report on. It is the difference between the objects the tree
    # held when the read finished and the ones it holds now, and its extent is excluded on the
    # source side alone: the write produced nothing for it, and there is no written extent to skip.
    surviving = {key for key, _ in _cst_spans(document)}
    touched = {key for key, _ in written_spans}
    touched |= {key for key, _ in source_spans if key not in surviving}
    return _Preserved(
        source=source,
        written=written,
        source_excluded=tuple(span for key, span in source_spans if key in touched),
        written_excluded=tuple(span for _, span in written_spans),
    )


def _cst_spans(document: Any) -> tuple[tuple[int, tuple[int, int]], ...]:
    """Where each object's text sits in the text the read was given, keyed by object identity.

    The concrete syntax tree reconstructs the input by concatenation, which is the property its own
    test asserts, so accumulating node lengths gives every object's extent without a second scan.
    """
    cst = document.cst
    if cst is None:
        raise _ExtentUnknown("the preserving read produced no concrete syntax tree")
    spans: list[tuple[int, tuple[int, int]]] = []
    at = 0
    for node in cst.nodes:
        end = at + len(node.text)
        if node.obj is not None:
            spans.append((id(node.obj), (at, end)))
        at = end
    return tuple(spans)


def _written_spans(document: Any, written: str) -> tuple[tuple[int, tuple[int, int]], ...]:
    """Where each TOUCHED object's text sits in what the library wrote.

    Rebuilt from the same two ingredients the preserving writer uses, the syntax tree and the
    ordinary formatter, and then checked against what the writer actually produced. A mismatch
    means this runner's idea of the output no longer matches the library's, so it raises rather
    than excluding the wrong bytes: excluding the wrong bytes is how a broken writer passes.
    """
    from idfkit.writers import IDFWriter

    cst = document.cst
    if cst is None:
        raise _ExtentUnknown("the preserving read produced no concrete syntax tree")

    formatter = IDFWriter(document, output_type="standard")
    live = {id(obj) for obj in document.all_objects}
    pieces: list[str] = []
    spans: list[tuple[int, tuple[int, int]]] = []
    emitted: set[int] = set()
    at = 0

    def emit(text: str, key: int | None) -> None:
        nonlocal at
        pieces.append(text)
        if key is not None:
            spans.append((key, (at, at + len(text))))
        at += len(text)

    # A node's text runs to the end of the blank line that separates it from the next statement, so
    # a touched object's WRITTEN extent is its formatted text plus the separator the writer emits
    # after it. Excluding only the formatted text would leave that separator to be compared against
    # the source's, where the two are different characters in different places, and every edited
    # case would fail on the writer's own punctuation rather than on anything it got wrong.
    for node in cst.nodes:
        if node.obj is None:
            emit(node.text, None)
            continue
        key = id(node.obj)
        if key not in live:
            # Detached from the document but still in the tree, which the writer skips. A removal
            # through `removeidfobject` takes the node out as well, so this branch is the other
            # way an object stops being written and it contributes nothing either way.
            continue
        emitted.add(key)
        if node.obj.source_text is not None:
            emit(node.obj.source_text, None)
        else:
            # The node's original text goes with it: the writer reuses that object's own field
            # comments rather than generating new ones, so a reconstruction that omitted it would
            # rebuild a different object and the self-check below would reject the run.
            # The object's own trailing blank lines, not a fixed two: the writer reuses whatever
            # separated this object from the next, so an object at the end of a file keeps its
            # single newline.
            separator = node.text[len(node.text.rstrip("\n")) :] or "\n\n"
            emit(f"{formatter.format_object(node.obj, node.text)}{separator}", key)

    added = [obj for obj in document.all_objects if id(obj) not in emitted]
    if added:
        # The newline that keeps an appended object off the author's last line is written for that
        # object and has no counterpart in the source, so it belongs inside its extent too.
        tail = pieces[-1] if pieces else ""
        lead = "\n" if tail and not tail.endswith("\n") else ""
        for obj in added:
            emit(f"{lead}{formatter.format_object(obj)}\n\n", id(obj))
            lead = ""

    rebuilt = "".join(pieces)
    if rebuilt != written:
        raise _ExtentUnknown(
            "this runner's reconstruction of the written text does not match what the library "
            "wrote, so it cannot say which bytes belong to a touched object. The reconstruction is "
            f"{len(rebuilt)} characters and the write is {len(written)}"
        )
    return tuple(spans)


def _apply_operations(document: Any, operations: Sequence[Operation]) -> None:
    """Apply a case's declared changes, in list order, through the library's own mutators.

    The corpus vocabulary is language-neutral and this is where it meets one library.
    """
    for operation in operations:
        if operation.op is OperationKind.ADD:
            fields = _coerced_fields(document, operation.type, operation.fields)
            document.add(operation.type, operation.name, **fields)
            continue

        obj = document[operation.type].get(operation.name)
        if obj is None:
            raise _ExtentUnknown(
                f"operation {operation.op.value!r} names {operation.type} {operation.name!r}, "
                f"which the document does not hold"
            )
        if operation.op is OperationKind.SET_FIELD:
            field = operation.field or ""
            setattr(obj, field, _coerced(document, operation.type, field, operation.value or ""))
        elif operation.op is OperationKind.UPDATE:
            _apply_update(document, obj, operation)
        elif operation.op is OperationKind.RENAME:
            obj.name = operation.to
        else:
            document.removeidfobject(obj)


def _apply_update(document: Any, obj: Any, operation: Operation) -> None:
    """Apply one ``update`` and hold the library to the outcome the case declares.

    The method is looked up on the object's class rather than on the object. An object that has no
    such method can still raise from attribute access on an unknown name, and that error must not
    pass for a refusal. Nothing is read from the call's return value: the two libraries return
    different things, a difference the naming register records.
    """
    method = getattr(type(obj), "update", None)
    if not callable(method):
        raise _OutcomeMismatch(
            f"operation 'update' on {operation.type} {operation.name!r}: the library has no update method on objects"
        )
    group = _coerced_fields(document, operation.type, operation.fields)
    try:
        obj.update(group)
    except Exception as error:  # whichever error the library raises, it is a refusal only if it names the entries
        if operation.outcome is OperationOutcome.REFUSED:
            _require_named(operation, error)
            return
        raise _OutcomeMismatch(
            f"operation 'update' on {operation.type} {operation.name!r} is declared applied, and the library "
            f"refused it: {type(error).__name__}: {error}"
        ) from error
    if operation.outcome is OperationOutcome.REFUSED:
        raise _OutcomeMismatch(
            f"operation 'update' on {operation.type} {operation.name!r} is declared refused, and the library "
            f"applied it"
        )


def _require_named(operation: Operation, error: Exception) -> None:
    """Hold a refusal to the entries the case says are refused.

    Both libraries list each refused entry on a line of its own, ``  - <entry>: <reason> (<detail>)``.
    An error that names none of the declared entries is not this refusal: it may be any failure at
    all, and accepting it would let a library whose ``update`` raised on every call pass.
    """
    lines = str(error).splitlines()
    missing = [entry for entry in operation.refused if not any(line.startswith(f"  - {entry}:") for line in lines)]
    if missing:
        raise _OutcomeMismatch(
            f"operation 'update' on {operation.type} {operation.name!r} is declared refused for "
            f"{list(operation.refused)!r}, and the library's error names no refused entry for {missing!r}: "
            f"{type(error).__name__}: {error}"
        ) from error


def _coerced_fields(document: Any, type_name: str, fields: Mapping[str, FieldValue] | None) -> dict[str, Any]:
    """An operation's ``fields`` coerced value by value, a wrapper key's groups member by member.

    The library's type description lists an extensible type's inner field names beside its own, so
    a group member is coerced by the same rule as a plain field. The description is read once per
    operation, not once per value.
    """
    kinds = _field_kinds(document, type_name)
    coerced: dict[str, Any] = {}
    for field, value in (fields or {}).items():
        if isinstance(value, str):
            coerced[field] = _coerced_as(kinds.get(field, frozenset()), value)
        else:
            coerced[field] = [
                {member: _coerced_as(kinds.get(member, frozenset()), text) for member, text in group.members.items()}
                for group in value
            ]
    return coerced


def _field_kinds(document: Any, type_name: str) -> dict[str, frozenset[str]]:
    """Each field of a type mapped to the kinds its description names.

    A field that also accepts a sizing keyword is described as a union, ``number|string``, and is
    numeric for the reader all the same. A description with no type is no kind at all.
    """
    return {
        item.name: frozenset((item.field_type or "").split("|")) - {""}
        for item in document.describe(type_name).fields
    }


def _coerced(document: Any, type_name: str, field: str, value: str) -> Any:
    """A case's text turned into the value this library's own reader would have made of it.

    A case says what a FILE would have said, so a numeric field written ``"3.0"`` has to arrive as
    the number the reader would have produced. Handing the text straight over instead would make
    every ``set-field`` on a numeric field a change even when the case wrote the value already
    held, which is the one property ``preserve-edit-no-op`` exists to check.

    The schema decides, not the text: a numeric-looking string in a string field stays a string,
    and a sizing sentinel in a numeric field stays a string too, because that is what the reader
    does with both.
    """
    return _coerced_as(_field_kinds(document, type_name).get(field, frozenset()), value)


def _coerced_as(kinds: frozenset[str], value: str) -> Any:
    """Text coerced under the kinds a field's description names: a number, an integer, or text."""
    if not kinds & {"number", "integer"}:
        return value
    try:
        number = float(value)
    except ValueError:
        return value  # a sentinel such as Autosize, which the reader also leaves as text
    return int(number) if "integer" in kinds and "number" not in kinds else number


def _missing_expectation(job: CaseJob, assertion: Assertion, path: Path) -> AssertionOutcome | None:
    """The error to report when a Tier 1 expectation file is absent, or ``None`` when it is there.

    The same shape :func:`_assert_epjson` uses for a missing ``expected.epJSON``: an assertion with
    nothing to compare against is a corpus fault, and reporting it as an error rather than passing
    over it is what stops an assertion nobody can evaluate from reading as a green tick. The advice
    differs because a Tier 1 expectation has no oracle to regenerate it from.
    """
    if path.is_file():
        return None
    return _errored(
        job.case_id,
        assertion,
        f"{path.name} is missing while the case declares the {assertion.value!r} assertion. Draft it with "
        f"tools/seed_tier1.py, read the draft against the rule that governs it, and commit it",
    )


def _validation_findings(document: Any) -> list[dict[str, Any]]:
    """Every finding the library reports for the document, in the corpus vocabulary.

    ``validate_document`` is called with every default in place, so what the corpus records is what
    an ordinary caller gets rather than a configuration only the suite asks for. The three severity
    arrays are concatenated into one list because rule 7 compares them as a single unordered
    multiset: neither library promises an order within an array, and a library that visited object
    types in a different order would otherwise fail every validation case for a property nobody
    claims.

    ``message`` is never serialized, for the reason assertion 4 gives about diagnostics: wording is
    a presentation choice each library is free to improve. The two are already known to differ,
    because one runtime distinguishes an int from a float and the other has no way to, and both
    renderings are correct.
    """
    from idfkit.validation import validate_document

    result = validate_document(document)
    return [
        {
            "object_type": issue.obj_type,
            "object_name": issue.obj_name,
            "field": issue.field,
            "code": issue.code,
            "severity": issue.severity.value,
        }
        for issue in (*result.errors, *result.warnings, *result.info)
    ]


def _introspection_snapshot(document: Any) -> dict[str, Any]:
    """One type description per object type the document holds, keyed by type name.

    The document decides which types are described, so a case pins exactly the types its input
    names and adding an object type to the input is what widens the assertion. Field entries stay
    in schema order, which rule 7 compares index by index: the order is the order a caller is shown
    the fields in, and a library that reordered them would be showing a different type.
    """
    from idfkit.introspection import describe_object_type

    described: dict[str, Any] = {}
    for obj_type in sorted(document.collections):
        description = describe_object_type(document.schema, obj_type)
        described[obj_type] = {
            "obj_type": description.obj_type,
            "memo": _jsonable(description.memo),
            "has_name": description.has_name,
            "is_extensible": description.is_extensible,
            "extensible_size": _jsonable(description.extensible_size),
            "required_fields": list(description.required_fields),
            "fields": [
                {key: _jsonable(getattr(described_field, key)) for key in INTROSPECTION_FIELD_KEYS}
                for described_field in description.fields
            ],
        }
    return {"object_types": described}


def _docs_url_snapshot(document: Any) -> dict[str, Any]:
    """The best documentation address per object type the document holds, or ``null`` for none.

    The version segment comes from the document's own version and never from a constant, so a
    library that hardcoded a release fails here the next time one ships. ``None`` is written as
    JSON ``null`` rather than omitted, because rule 3 makes absent and ``null`` different: a type
    the library has no address for is a fact the corpus records, and a type it dropped entirely is
    a difference.
    """
    from idfkit.docs import docs_url_for_object

    addresses: dict[str, Any] = {}
    for obj_type in sorted(document.collections):
        address = docs_url_for_object(obj_type, document.version, document.schema)
        addresses[obj_type] = (
            None
            if address is None
            else {"url": address.url, "doc_set": address.doc_set, "version": address.version, "label": address.label}
        )
    return {"object_types": addresses}


def _type_lookup_snapshot(document: Any, queries: Mapping[str, Any]) -> dict[str, Any]:
    """What the library returns when a caller names an object type, and what that read left behind.

    The queried names are the keys of the expectation's ``lookups`` object, so the case file alone
    decides which spellings are exercised and the runner never invents one. Each query records the
    object names the collection accessor returned, in order, and what the membership test said, so
    that a library whose ``in`` disagrees with its ``[]`` fails here rather than agreeing by
    halves.

    ``object_types_after`` is taken after every query has run, and it is what makes a read that
    mutates the document a finding. Both libraries used to file an empty collection under whatever
    name was asked for, so probing three misspellings left three keys behind, visible to every
    later iteration over the document. It is sorted because the order of a document's type list is
    already compared by assertions 2 and 3; what this assertion adds is the *set*.
    """
    lookups: dict[str, Any] = {}
    for written in queries:
        collection = document[written]
        lookups[written] = {
            "names": [obj.name for obj in collection],
            "present": written in document,
        }
    return {"lookups": lookups, "object_types_after": sorted(document.collections)}


def _diagnostic_entry(diagnostic: Any) -> dict[str, Any]:
    """One finding in the corpus vocabulary: what kind, where, and in which type.

    `message` is never included, and that is the whole design of this assertion. Wording is a
    presentation choice each library should stay free to improve; pinning it would turn every
    improvement into a conformance failure, and the suite would be edited to match rather than
    believed. `code` carries the meaning instead, from a table both libraries derive mechanically
    from Python's exception hierarchy.

    `typeName` is the corpus spelling of Python's `obj_type`. The runner renames and never
    reshapes: the casing difference between the two libraries is recorded in the naming register as
    idiomatic, not as a gap, and it must not leak into what the corpus compares.
    """
    return {
        "code": getattr(diagnostic, "code", None),
        "line": getattr(diagnostic, "line", None),
        "typeName": getattr(diagnostic, "obj_type", None),
    }


def _assert_diagnostics(job: CaseJob, parse: _Parse, limit: int) -> AssertionOutcome:
    """Assertion 4: parse findings against ``expected.diag.json``, as an unordered multiset.

    Two paths, one expectation. A read that FAILED reports the findings its error carried; a read
    that SUCCEEDED reports the recoverable findings the returning path hands back. Which path a
    case exercises is a property of its input, not something it declares, so the assertion reads
    whichever one applies and compares the same shape either way.

    Unordered, because the order findings are noticed in is an implementation detail of the scan
    and not something either library promises. A multiset rather than a set, because two skips of
    the same type at different lines are two findings and collapsing them would hide exactly the
    bug this assertion was built to catch.
    """
    path = job.case_dir / EXPECTED_DIAGNOSTICS
    missing = _missing_expectation(job, Assertion.DIAGNOSTICS, path)
    if missing is not None:
        return missing

    expected = json.loads(path.read_text(encoding="utf-8"))
    differences: list[Any] = []

    # `diagnostics`: the findings from whichever path this input actually takes. A read that FAILED
    # reports what its error carried; a read that SUCCEEDED reports what the returning path gave.
    if "diagnostics" in expected:
        found = (
            [_diagnostic_entry(d) for d in parse.diagnostics]
            if parse.outcome is ParseOutcome.FAILURE
            else _recoverable_findings(job)
        )
        differences.extend(
            compare_unordered(found, expected["diagnostics"], path=json_pointer("diagnostics")).differences
        )

    # `recoverable`: the returning path, asked for explicitly.
    #
    # Needed because an input whose strict parse fails never reaches the returning path above, and
    # the returning path is half of what this feature closed. A case that wants to compare it says
    # so, and gets it whatever strict mode did.
    if "recoverable" in expected:
        differences.extend(
            compare_unordered(
                _recoverable_findings(job),
                expected["recoverable"],
                path=json_pointer("recoverable"),
            ).differences
        )

    return _from_comparison(job.case_id, Assertion.DIAGNOSTICS, Comparison(tuple(differences)), limit)


def _recoverable_findings(job: CaseJob) -> list[dict[str, Any]]:
    """The findings the returning path hands back for this input, in the corpus vocabulary.

    One call, with no handler installed beforehand, which is what SC-006 asks for.
    """
    import idfkit

    if job.input_file is not InputFile.IDF:
        # epJSON has no returning path in this library, and its parser builds no diagnostics at
        # all: `_parse_objects` drops a malformed object with a bare `continue`. Recorded in the
        # parity ledger against `parse-diagnostics`, and reported here as no findings rather than
        # as an error, so the comparison says plainly what is missing.
        return []

    result = idfkit.load_idf_with_diagnostics(str(job.input_path))
    return [_diagnostic_entry(d) for d in result.diagnostics]


def _assert_validation(job: CaseJob, document: Any, limit: int) -> AssertionOutcome:
    """Assertion 5: validation findings against ``expected.validation.json``, as a multiset."""
    path = job.case_dir / EXPECTED_VALIDATION
    missing = _missing_expectation(job, Assertion.VALIDATION, path)
    if missing is not None:
        return missing

    expected = json.loads(path.read_text(encoding="utf-8"))
    findings = _validation_findings(document)
    comparison = compare_unordered(findings, expected["findings"], path=json_pointer("findings"))
    return _from_comparison(job.case_id, Assertion.VALIDATION, comparison, limit)


def _assert_introspection(job: CaseJob, document: Any, limit: int) -> AssertionOutcome:
    """Assertion 6: type descriptions against ``expected.introspection.json``."""
    path = job.case_dir / EXPECTED_INTROSPECTION
    missing = _missing_expectation(job, Assertion.INTROSPECTION, path)
    if missing is not None:
        return missing

    expected = json.loads(path.read_text(encoding="utf-8"))
    comparison = compare_values(_introspection_snapshot(document), expected)
    return _from_comparison(job.case_id, Assertion.INTROSPECTION, comparison, limit)


def _assert_docs_url(job: CaseJob, document: Any, limit: int) -> AssertionOutcome:
    """Assertion 7: documentation addresses against ``expected.docs-url.json``."""
    path = job.case_dir / EXPECTED_DOCS_URL
    missing = _missing_expectation(job, Assertion.DOCS_URL, path)
    if missing is not None:
        return missing

    expected = json.loads(path.read_text(encoding="utf-8"))
    comparison = compare_values(_docs_url_snapshot(document), expected)
    return _from_comparison(job.case_id, Assertion.DOCS_URL, comparison, limit)


def _assert_type_lookup(job: CaseJob, document: Any, limit: int) -> AssertionOutcome:
    """Assertion 8: collection lookup by type name against ``expected.type-lookup.json``."""
    path = job.case_dir / EXPECTED_TYPE_LOOKUP
    missing = _missing_expectation(job, Assertion.TYPE_LOOKUP, path)
    if missing is not None:
        return missing

    expected = json.loads(path.read_text(encoding="utf-8"))
    comparison = compare_values(_type_lookup_snapshot(document, expected["lookups"]), expected)
    return _from_comparison(job.case_id, Assertion.TYPE_LOOKUP, comparison, limit)


def _from_comparison(
    case_id: str,
    assertion: Assertion,
    comparison: Comparison,
    limit: int,
    extra: tuple[str, ...] = (),
) -> AssertionOutcome:
    """Turn a comparison into an outcome, rendered eagerly through ``compare.py``'s own layout.

    :class:`compare.AssertionReport` already prints the exit contract: the case id, the library,
    the assertion, the differing value, and the path to both sides. The runner takes that block
    verbatim rather than composing a second one, so the two can never drift apart.
    """
    report = AssertionReport(case_id=case_id, library=LIBRARY, assertion=assertion, comparison=comparison)
    if report.passed:
        return AssertionOutcome(case_id, assertion, Status.PASSED)
    first = comparison.first
    return AssertionOutcome(
        case_id,
        assertion,
        Status.FAILED,
        f"{comparison.count} difference(s), left is {LIBRARY.value}",
        (*report.render(limit=limit or None), *(f"  {line}" for line in extra)),
        first.render() if first is not None else "",
    )


# ---------------------------------------------------------------------------
# Execution, serial or pooled
# ---------------------------------------------------------------------------

_WORKER_LIBRARY: LibraryUnderTest | None = None
_WORKER_LIMIT: int = DEFAULT_DIFFERENCE_LIMIT


def _worker_init(library_root: str, limit: int) -> None:
    """Import the library once per worker process. Schema loading is cached per process."""
    global _WORKER_LIBRARY, _WORKER_LIMIT  # a pool initializer has no other channel into the worker
    _WORKER_LIBRARY = import_library(Path(library_root))
    _WORKER_LIMIT = limit


def _worker_run(job: CaseJob) -> CaseOutcome:
    """The pool entry point. Module level so it pickles."""
    return run_case(job, _WORKER_LIMIT)


def _worker_count(requested: int, case_count: int) -> int:
    """How many processes to use. Zero means decide from the corpus size."""
    if requested > 0:
        return min(requested, max(case_count, 1))
    if case_count < POOL_THRESHOLD:
        return 1
    return max(1, min(os.cpu_count() or 1, MAX_POOL_WORKERS, case_count))


def execute(jobs: Sequence[CaseJob], library: LibraryUnderTest, limit: int, jobs_requested: int) -> list[CaseOutcome]:
    """Run every job, in manifest order in the report whatever order they finish in."""
    workers = _worker_count(jobs_requested, len(jobs))
    if workers <= 1 or len(jobs) <= 1:
        return [run_case(job, limit) for job in jobs]

    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=_worker_init,
        initargs=(str(library.root), limit),
    ) as pool:
        results = list(pool.map(_worker_run, jobs))
    return results


# ---------------------------------------------------------------------------
# The exception register: outstanding, stale, and unexercisable entries
# ---------------------------------------------------------------------------


def reconcile(report: RunReport, divergences: Sequence[Divergence], selected: Iterable[str]) -> None:
    """Sort every failure and every register entry into the buckets the exit contract distinguishes.

    An outstanding exception is reported and does not block. A stale one blocks. An entry naming an
    assertion its case never declares can never be exercised, so it blocks too: it looks like
    coverage and is not.
    """
    selected_ids = set(selected)
    by_case = {case.case_id: case for case in report.cases}
    accepted: set[tuple[str, Assertion]] = set()

    for divergence in divergences:
        if divergence.case not in selected_ids:
            report.unselected_exceptions += 1
            continue
        case = by_case.get(divergence.case)
        outcome = case.outcome_for(divergence.assertion) if case else None
        if outcome is None:
            report.unexercisable.append(
                (
                    divergence,
                    f"case {divergence.case!r} does not declare the {divergence.assertion.value!r} assertion, "
                    f"so this entry can never be exercised",
                )
            )
            continue
        if outcome.status is Status.SKIPPED:
            report.deferred_exceptions.append(divergence)
            continue
        if outcome.status is Status.PASSED:
            report.stale.append(divergence)
            continue
        if outcome.status is Status.FAILED:
            accepted.add((divergence.case, divergence.assertion))
            report.outstanding.append((divergence, outcome))

    for case in report.cases:
        for outcome in case.outcomes:
            if outcome.blocks and (outcome.case_id, outcome.assertion) not in accepted:
                report.blocking.append(outcome)


# ---------------------------------------------------------------------------
# Printing
# ---------------------------------------------------------------------------


def _print_block(title: str, body: Iterable[str]) -> None:
    lines = list(body)
    if not lines:
        return
    print()
    print(title)
    for line in lines:
        print(f"  {line}")


def print_report(report: RunReport) -> None:
    """Print the whole run, in the order a reader needs it: what ran, what broke, what is accepted."""
    print("idfkit conformance runner")
    print(f"  corpus     {report.corpus_root}")
    print(f"  level      {report.level.describe()}")
    print(f"  library    {report.library.describe()}")
    print(f"  register   {report.register_note}")
    print(f"  selection  {report.selected} of {report.total} case(s)")

    if report.total == 0:
        print()
        print(f"no cases in the corpus: {report.corpus_root / CASES_DIR} holds none yet, so there is nothing to check")
    elif report.selected == 0:
        print()
        print("no case matched the selection, so nothing ran")

    _print_block(
        "failures not in known-divergence.toml (exit 1)",
        (line for outcome in report.blocking if outcome.status is Status.FAILED for line in outcome.render()),
    )
    # An errored assertion is a corpus or environment problem, not a library disagreement, so it is
    # never allowlistable and is kept out of the failure block where a reader would look for one.
    _print_block(
        "assertions the runner could not evaluate (exit 1)",
        (line for outcome in report.blocking if outcome.status is Status.ERRORED for line in outcome.render()),
    )
    _print_block(
        "stale exceptions: these cases now pass, so remove their entries (exit 1)",
        (
            line
            for divergence in report.stale
            for line in (
                f"{divergence.case}: {divergence.library.value}: {divergence.assertion.value} now passes",
                f"    remove this entry from {DIVERGENCE_FILE}. A stale exception is removed by the change "
                f"that fixes the bug",
                f"    issue: {divergence.issue}",
            )
        ),
    )
    _print_block(
        "exceptions that can never be exercised, so remove them (exit 1)",
        (
            line
            for divergence, why in report.unexercisable
            for line in (f"{divergence.case}: {divergence.assertion.value}: {why}", f"    issue: {divergence.issue}")
        ),
    )
    # T038: outstanding exceptions are normal output, never behind a flag. A silent allowlist is how
    # a temporary exception becomes permanent.
    _print_block(
        "outstanding exceptions: accepted, tracked, still failing",
        (
            line
            for divergence, outcome in report.outstanding
            for line in (
                f"{divergence.case}: {divergence.library.value}: {divergence.assertion.value}",
                f"    issue:    {divergence.issue}",
                f"    observed: {divergence.observed}",
                f"    expected: {divergence.expected}",
                *((f"    now:      {outcome.first_difference}",) if outcome.first_difference else ()),
            )
        ),
    )
    _print_block(
        "exceptions not evaluated: their assertion is skipped",
        (
            f"{divergence.case}: {divergence.assertion.value}: {divergence.issue}"
            for divergence in report.deferred_exceptions
        ),
    )
    _print_block(
        "skipped assertions",
        (
            f"{outcome.case_id}: {outcome.assertion.value}: {outcome.reason}"
            for case in report.cases
            for outcome in case.outcomes
            if outcome.status is Status.SKIPPED
        ),
    )

    if report.unselected_exceptions:
        print()
        print(
            f"{report.unselected_exceptions} exception(s) were not evaluated because --case or --tag "
            f"excluded their case. Run without a filter before trusting a green result"
        )

    counts = report.counts()
    print()
    print(
        f"{report.selected} case(s), {report.assertion_count} assertion(s): "
        f"{counts[Status.PASSED]} passed, {counts[Status.FAILED]} failed, "
        f"{counts[Status.ERRORED]} errored, {counts[Status.SKIPPED]} skipped; "
        f"{len(report.outstanding)} outstanding exception(s); "
        f"level {report.level.value or 'unpinned'}; {report.seconds:.2f}s"
    )
    print("PASS" if report.green else "FAIL")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    """The CLI. ``--library`` takes a path, never a language word: the runner file fixes the language."""
    parser = argparse.ArgumentParser(
        prog="run.py",
        description="Run the idfkit conformance corpus against a checkout of the Python library.",
        epilog=(
            "Exit 0 when every case passes or every failure is listed in known-divergence.toml, "
            "1 for a blocking failure, a stale exception, or a corpus fault, and 2 when the run "
            "could not start."
        ),
    )
    parser.add_argument(
        "--library",
        required=True,
        type=Path,
        metavar="PATH",
        help="path to the idfkit checkout to test, for example ../idfkit",
    )
    parser.add_argument(
        "--case",
        action="append",
        default=[],
        metavar="ID",
        help="run only this case. Repeatable",
    )
    parser.add_argument(
        "--tag",
        action="append",
        default=[],
        metavar="TAG",
        help=f"run only cases carrying this hazard tag ({', '.join(t.value for t in Tag)}). Repeatable",
    )
    parser.add_argument(
        "--corpus",
        type=Path,
        default=REPO_ROOT,
        metavar="PATH",
        help="root of the conformance corpus (default: the repository this runner lives in)",
    )
    parser.add_argument(
        "--level",
        metavar="conformance-YYYY.N",
        help="report against this level instead of the repository's git tag",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        default=0,
        metavar="N",
        help="worker processes. 0 decides from the corpus size (default)",
    )
    parser.add_argument(
        "--max-differences",
        type=int,
        default=DEFAULT_DIFFERENCE_LIMIT,
        metavar="N",
        help=f"differences printed per failing assertion, 0 for all (default: {DEFAULT_DIFFERENCE_LIMIT}). "
        f"The total is always printed",
    )
    return parser


def _parse_tags(values: Sequence[str]) -> tuple[Tag, ...]:
    tags: list[Tag] = []
    for value in values:
        try:
            tags.append(Tag(value))
        except ValueError as error:
            raise RunnerError(f"--tag {value!r} is not in the taxonomy: {', '.join(t.value for t in Tag)}") from error
    return tuple(tags)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the corpus and return the exit code. Never raises out of a corpus or library problem."""
    args = build_parser().parse_args(argv)
    started = time.perf_counter()

    try:
        tags = _parse_tags(args.tag)
        library = import_library(args.library)
    except RunnerError as error:
        print(f"run.py: {error}", file=sys.stderr)
        return EXIT_UNUSABLE

    corpus_root = args.corpus.expanduser().resolve()

    # Preflight, so the exit contract's dedicated row for a missing expectation prints the case id
    # rather than a loader traceback.
    try:
        manifest = load_manifest(corpus_root / MANIFEST_FILE)
    except CorpusError as error:
        print(f"run.py: {error}", file=sys.stderr)
        return EXIT_FAILED

    missing = [
        entry.id
        for entry in manifest.entries()
        if entry.truth is Truth.ORACLE and not (corpus_root / CASES_DIR / entry.id / EXPECTED_EPJSON).is_file()
    ]
    if missing:
        for case_id in missing:
            print(
                f"run.py: case {case_id}: {EXPECTED_EPJSON} is missing while truth = oracle. "
                f"Generate it with tools/regenerate.sh and commit it",
                file=sys.stderr,
            )
        return EXIT_FAILED

    register_path = corpus_root / DIVERGENCE_FILE
    try:
        corpus = load_corpus(corpus_root, require_divergences=False)
    except CorpusError as error:
        print(f"run.py: {error}", file=sys.stderr)
        return EXIT_FAILED

    try:
        level = detect_level(corpus_root, manifest, args.level)
        jobs = build_jobs(corpus, args.case, tags)
    except RunnerError as error:
        print(f"run.py: {error}", file=sys.stderr)
        return EXIT_UNUSABLE

    register_note = (
        f"{len(corpus.divergences.entries)} entry(ies) in {DIVERGENCE_FILE}"
        if register_path.is_file()
        else f"{DIVERGENCE_FILE} is absent, so no failure is accepted"
    )
    report = RunReport(
        library=library,
        level=level,
        corpus_root=corpus_root,
        register_note=register_note,
        selected=len(jobs),
        total=len(corpus.manifest.oracle) + len(corpus.manifest.convention),
    )
    limit = max(args.max_differences, 0)
    report.cases = execute(jobs, library, limit, args.jobs)
    reconcile(report, corpus.divergences.for_library(LIBRARY), (job.case_id for job in jobs))
    report.seconds = time.perf_counter() - started

    print_report(report)
    return EXIT_OK if report.green else EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
