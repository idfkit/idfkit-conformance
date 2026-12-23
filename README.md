<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/idfkit/idfkit-brand/identity-2026.5/marks/mark-on-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/idfkit/idfkit-brand/identity-2026.5/marks/mark-on-light.svg">
    <img alt="idfkit" width="72" src="https://raw.githubusercontent.com/idfkit/idfkit-brand/identity-2026.5/marks/tile.png">
  </picture>
</p>

# idfkit-conformance

The conformance corpus and governance registers that hold idfkit and idfkit-js to one behaviour.

[idfkit](https://idfkit.com) · [Developers](https://developers.idfkit.com) · [EnergyPlus docs](https://docs.idfkit.com) · [Envelop](https://app.idfkit.com) · [MCP](https://mcp.idfkit.com) · [Shoebox](https://shoebox.idfkit.com) · [GitHub](https://github.com/idfkit)

[![Release](https://img.shields.io/github/v/release/idfkit/idfkit-conformance?filter=governance-*&label=governance)](https://github.com/idfkit/idfkit-conformance/releases) [![Build status](https://img.shields.io/github/actions/workflow/status/idfkit/idfkit-conformance/governance.yml?branch=main)](https://github.com/idfkit/idfkit-conformance/actions/workflows/governance.yml?query=branch%3Amain) [![License](https://img.shields.io/github/license/idfkit/idfkit-conformance)](https://github.com/idfkit/idfkit-conformance/blob/main/LICENSE)

## Read this first: the coverage this corpus does NOT have

Partial coverage is easy to mistake for complete coverage. Six gaps are open.

### EnergyPlus 26.1.0 only

Every case declares `energyplus_version = "26.1.0"`, and every committed expectation was produced by
that release. Bracketing the corpus with an older release, 9.2.0 for example, would catch
version-sensitive drift: schema changes, field renames, extensible-group reshaping. Nothing here
catches that today. This is a known gap, not a closed question.

### Diagnostics are compared, since feature 002

Assertion 4 matches parse findings against `expected.diag.json`. It was deferred through the first
phase and both runners skipped it, because it was the one assertion that needed changes inside the
libraries: `ParseDiagnostic` carried free-text `message`, `line` and `typeName` with no stable code,
so a case tagged `malformed` proved only that the parse failed, not that it failed for the stated
reason. Both sides now carry a `code` from the shared vocabulary, and the assertion runs.

It compares an unordered multiset of `(code, line, typeName)` and **never** message text. Wording is
a presentation choice each library should stay free to improve, and pinning it would turn every
improvement into a conformance failure. A multiset rather than a set, because two skips of the same
type at different lines are two findings.

Both paths are compared. `diagnostics` in the expectation is the findings from whichever path the
input takes: what the error carried if the read failed, what the returning path gave if it did not.
`recoverable` names the returning path explicitly, which a case needs when its input fails a strict
read and the recoverable behaviour is still worth checking.

### The TypeScript library's file reading is not tested

The TypeScript runner decodes the input file itself and hands a string to the parser. The Python
runner hands over the path, so the library decodes the file (rule 6 of `runners/compare.md`):

```js
const text = readFileSync(job.inputPath).toString('latin1');
library.core.parseIdf(text, schema);
```

```python
document = idfkit.parse_idf(job.input_path)
```

The cost on the TypeScript side is that the read-from-disk entry point, `loadIdf`, is never
exercised. A bug that lives in its decode step rather than in the parse step is invisible to every
case in this corpus, no matter how many cases are added. The runner decoded for Python too until it
was found to hide a fix: it reported idfkit#186 as open long after the library read UTF-8 correctly.

This is not hypothetical. `loadIdf` refuses any IDF file carrying a UTF-8 byte-order mark, because
the mark survives a latin-1 decode as three visible characters and the version detector then anchors
its pattern past them, so the file is reported as versionless. Python reads the same file correctly.
That is a one-sided divergence of exactly the kind this corpus exists to catch, and it was reported
from downstream rather than found here.
See [idfkit-js#28](https://github.com/idfkit/idfkit-js/issues/28).

Closing this gap needs a check that calls the TypeScript library's own reader, which no `input.idf` plus
`expected.epJSON` pair can express. That is what the `checks/` directory is for. It exists now, and
its one member, `weather-monthly`, is about a weather file rather than about this gap: reading an
IDF from disk is still open.

A second consequence, worth stating separately: cases are curated from a sweep of the EnergyPlus
example files, so the corpus only sees hazards that EnergyPlus's own files exhibit. Byte-order marks,
CRLF line endings, and the other things real editors emit are not in that set. Nine `preserve-*`
cases were donated in `conformance-2026.9` to close part of that, and they close it for the parse
and the write; they do not close it for the read from disk, which is this section's subject.

**Assertion 9 lives on this side of the boundary too.** `preserved-text` proves that a library
reproduces the text its read was GIVEN, not that it reproduces a file's bytes. The runners decode
the input themselves, as above, so what the assertion holds each library to is a string in, the same
string out. Two defects live on the other side of that line and neither is closed by it: the
TypeScript reader refuses an IDF file carrying a byte-order mark, recorded above against
idfkit-js#28, and Python's `save_idf` opens its destination without `newline=""`, so the standard
library translates every line feed to the platform's own convention on the way out. On Windows a
byte-identical write therefore becomes a byte-different file, and the first language's byte-identity
claim is platform-dependent. Both need the reserved `checks/` directory to close.

### Weather retrieval is not covered, and `tier1` does not claim it

Four Tier 1 capabilities were ported into the JavaScript library under the API unification.
`conformance-2026.6` proves three of them: validation, type introspection and documentation
addresses. The fourth, `weather-index`, has no case and cannot have one in this corpus's shape.

A case is an input file, a parsed document, and an assertion about what the library made of it.
Resolving a weather station is none of those. There is no IDF that names a station, no document
state that changes when one is found, and nothing for an expectation file to hold. Closing this
needs the same `checks/` directory the file-reading gap needs, and for the same reason: the claim
is about a library's behaviour rather than about a document's content.

**The directory now exists and does not close this.** `weather-monthly` is about reading the EPW
text a retrieval produced, not about the retrieval that produced it: it hands each library committed
bytes and asks what it made of them. Resolving a station still has no check, and `weather-index`
stays where this section puts it.

`weather-index` is `partial` for TypeScript in the parity ledger, which records what the two
libraries do and does not depend on this corpus. What proves the port instead is a documented
build-time warm-up and a run with the network switched off, which is where the specification puts
it. The `tier1` tag therefore means "the Tier 1 capabilities this corpus can express", not "every
Tier 1 capability", and a green `--tag tier1` is not a statement about weather.

### The two writers' output is not compared against each other, and cannot be

The naming register once said this corpus proves that both libraries render the same string for
the same model. It does not, and it is not able to.

`runners/compare.md` forbids comparing the two libraries textually, for a good reason set out
there: a formatting difference and a value difference are not the same finding, and a comparator
that is textual anywhere is textual everywhere. What assertion 3 does instead is re-parse each
library's own IDF output and compare the resulting *document* to the original, which catches a field
that moved or a value that was lost and says nothing about the bytes in between.

Assertion 9 is not an exception to this and must not be read as one. It compares a library's output
to **that same library's own input**, never to the other library's output, and its whole content is
that nothing was re-rendered. Rule 1 states the exception as a direction rather than as an assertion
number precisely so the next byte comparison cannot be added by precedent.

The bytes do differ, and the differences are real. Round-tripping one file through both writers
gives 2-space indentation against 4, insertion order against sorted order, a `!-Generator idfkit`
header on one side only, and different comment capitalisation. None of it is a defect, none of it
is hidden, and neither writer was changed to make the other's output appear: the parity ledger
records `write` as `partial` on both sides with the differences stated, which is where a claim
about output belongs.

So a green run is a statement about what each library understood, never about what it typed.

### Three byte-hazard cases declare an assertion neither library can evaluate

`preserve-empty`, `preserve-comments-only` and `preserve-duplicate-name` declare `preserved-text`
and it is skipped in both languages, because both readers refuse their inputs and a refused read
leaves nothing to write. `preserve-unterminated-final` is skipped on the TypeScript side alone, for
the same reason.

The first three fail for one cause between them: both libraries resolve their schema from a Version
statement in the file, and an empty file, a file of comments and a file whose duplicate name stops
the read have no readable model. The declared parse outcome is that refusal, which both libraries
agree on exactly, so those cases still earn their keep on assertion 1.

What they do not yet pin is the writer hazard they were donated for: that a file with nothing to
anchor comes back whole, and that the characters of a statement the read REJECTED survive a write.
The second needs a read that succeeds while rejecting a statement, which neither library offers
today. The assertion is declared rather than dropped so that a library which later reads one of
these files starts being held to the property with no corpus change, and so that the gap is visible
as a skip in every run rather than as an absence nobody sees.

## What this repository holds

A cross-language conformance corpus for the two idfkit libraries:

- **`idfkit`**, the Python library.
- **`@idfkit/core`**, the TypeScript library.

Both read and write the same EnergyPlus formats, IDF and epJSON. Two implementations of one
schema-driven format drift silently, because each side passes its own suite. Passing your own tests
is not evidence. This repository holds the evidence that is external to both.

Expectations are produced by EnergyPlus `ConvertInputFormat`, generated **offline** and committed
alongside each case. Neither library's CI needs EnergyPlus installed, and neither library's output
is ever the expectation. The corpus can therefore report both libraries as wrong, which is what
happened on the first fixture written.

## Why `known-divergence.toml` ships populated

The corpus lands with real, currently failing disagreements already recorded in
`known-divergence.toml`, each carrying a link to the issue tracking its resolution. That is
deliberate. It lets the corpus go green on arrival and start blocking **new** drift immediately,
before the bugs it already found are fixed. A suite that must be green before it can land never
lands.

The register is not a mute button:

- `issue` is mandatory. An exception without a tracked resolution is indistinguishable from an
  accepted bug.
- The runners **report** every outstanding exception in their output rather than suppressing it. A
  silent allowlist is how a temporary exception becomes permanent.
- An entry whose case now passes is a **failure**, not a pass. Stale entries are removed by the
  change that fixes the bug.

## Running the corpus

Requirements: Python 3.10+ and Node 20+. No EnergyPlus, no simulation software of any kind.

```bash
# From the root of this repository, with checkouts of both libraries available.
python runners/run.py   --library /path/to/idfkit
node   runners/run.mjs  --library /path/to/idfkit-js
```

One case, or one tag, when you are chasing a single hazard:

```bash
python runners/run.py   --library /path/to/idfkit    --case naming-blank-vs-absent
node   runners/run.mjs  --library /path/to/idfkit-js --tag  extensible
```

Both runners implement the same exit contract.

| Condition | Exit | Output |
| --------- | ---- | ------ |
| All cases pass, no exceptions outstanding | 0 | Case count, level, elapsed |
| All failures are listed in `known-divergence.toml` | 0 | Same, plus each outstanding exception with its issue link |
| A failure is not in the allowlist | 1 | Case id, library, assertion, the differing value, and the path to both sides |
| An allowlisted case now passes | 1 | Case id, and the instruction to remove the stale entry |
| A case's `expected.epJSON` is missing while `truth = "oracle"` | 1 | Case id |

**Case count**: 74 cases, 226 assertions, at level `conformance-2026.17`. The runtime below was
measured at `conformance-2026.7`, on 56 cases and 148 assertions, and has not been remeasured since.

**Measured runtime** (SC-005), measured 2026-09-03. No runner invokes EnergyPlus: every assertion
reads, writes, validates or introspects, so the corpus runs anywhere the libraries install.

| Library | Wall clock | Result |
| ------- | ---------- | ------ |
| Python `idfkit` | 0.65 to 0.96 s | 132 passed, 16 failed, 0 skipped; 14 allowlisted |
| TypeScript `@idfkit/core` | 0.11 to 0.20 s | 141 passed, 7 failed, 0 skipped; 6 allowlisted |

A range rather than a figure, from repeated runs on one machine. A single number implies a
precision that a warm cache and a busy laptop do not support, and the only question the budget
asks is which side of five minutes this falls on.

The budget is under 5 minutes per library. Both runners are three orders of magnitude inside it, so
the budget is not a constraint on how the corpus grows: at this rate the case set could grow past
10,000 cases before the limit came into view. Nothing is skipped: the diagnostics assertion was the
last deferred one and feature 002 landed it, so every assertion every case declares is evaluated.

Most failures above are recorded entries in `known-divergence.toml`, which is why the corpus lands
with its disagreements visible rather than hidden. **Both runners currently exit 1**: landing
assertion 4 found two divergences that are not yet in the allowlist, `malformed-stray-comment` on
Python only and `malformed-missing-semicolon` on both, and neither can be recorded until it has a
real tracking issue. Both runners return to 0 when those two are filed and entered.

## Layout

```text
cases/
  <case-id>/
    case.toml                   # title, tags, EnergyPlus version, why this case exists
    input.idf                   # or input.epJSON
    expected.epJSON             # generated by ConvertInputFormat, committed
    expected.diag.json          # expected diagnostics; malformed cases only, not yet compared
    expected.validation.json    # expected validation findings; tier1 cases
    expected.introspection.json # expected type descriptions; tier1 cases
    expected.docs-url.json      # expected documentation addresses; tier1 cases
    expected.type-lookup.json   # expected collection lookups by type name
    after.idf                   # the input with the case's operations made textually
    expected.after.epJSON       # generated by ConvertInputFormat from after.idf, committed
manifest.json            # index: every case, its tags, which assertions apply
runners/
  run.py                 # Python runner, over cases/
  run.mjs                # JavaScript runner, over cases/
  weather_check.py       # Python entry point for checks/weather-monthly
  weather-check.mjs      # JavaScript entry point for checks/weather-monthly
  compare.md             # the normative comparison rules
  validate.md            # the normative validation semantics, which assertion 5 checks
checks/
  README.md              # why a claim lands here rather than in cases/, and what a check owes
  <check-id>/
    check.md             # what is claimed, the oracle, the assertions, the coverage it lacks
    fixtures/            # the check's own inputs, committed rather than fetched
    expected/            # the check's own committed expectations
tools/
  regenerate.sh          # re-run ConvertInputFormat over every input.idf and after.idf (maintainer task)
  seed_tier1.py          # draft the Tier 1 expectations (maintainer task; read its header)
governance/              # naming.toml and parity.toml, read at a pinned governance tag
known-divergence.toml    # accepted failures, each with an issue link
```

`checks/` holds the cross-library claims that are not expressible as an input file with an expected
epJSON. The contract reserved it at landing and said the directory would be created when the first
such check was written; `weather-monthly` is that first one. `manifest.json` indexes them in its
own `checks` section, separate from the two case sections and shaped differently, because a check
has no input document, no epJSON expectation and no place in either. `checks/README.md` says what a
check owes; the manifest says which ones exist and which libraries have a recorded result.

A check runs from its own entry point rather than from `run.py` or `run.mjs`. Those run cases, and
a case is a shape this claim does not have.

    node runners/weather-check.mjs --library /path/to/idfkit-js
    python runners/weather_check.py --library /path/to/idfkit

## The assertions

| # | Assertion | Ships |
| - | --------- | ----- |
| 1 | Parse outcome matches the declared expectation, succeeds or fails as stated | now |
| 2 | Canonical epJSON of the parsed document equals `expected.epJSON` | now |
| 3 | Round trip: re-parsing the library's own IDF output deep-equals the original document | now |
| 4 | Diagnostics match `expected.diag.json` as an unordered multiset of `(code, line, typeName)`, never on message text | now |
| 5 | Validation findings match `expected.validation.json` as an unordered multiset, never on message text | now |
| 6 | Type descriptions match `expected.introspection.json` | now |
| 7 | Documentation addresses match `expected.docs-url.json` | now |
| 8 | Collection lookups by object type name match `expected.type-lookup.json` | now |

Assertion 8 is the one assertion that is not about a document at all. It asks what a library
returns when a caller names an object type, which is where the two libraries disagreed most
plainly: `d["zone"]` was empty in Python while `doc.all('zone')` returned every zone in
TypeScript, on the same file, neither raising. No parse-level case can catch that, because the
disagreement lives on the accessor rather than in what either library parsed. `runners/compare.md`
holds its normative rule, including why an unknown type name is empty rather than an error.

Each case declares which assertions apply to it. `runners/compare.md` holds the normative
comparison rules, and it is the file to read before arguing about a result: values rather than text,
a relative tolerance of 1e-12, integer against float is not a difference, object key order is not
compared, IDF field order is compared only in assertion 3, strings are case-sensitive, and the
library decides how to decode an IDF.

Assertions 5 to 7 are the Tier 1 assertions and they differ from the first four in one way that
matters: **they have no oracle.** `ConvertInputFormat` converts a file. It does not validate one,
does not describe a type, and does not build a documentation address, so no authority outside the
two libraries can rule on what they should produce. What rules instead is written down:
`runners/validate.md` for assertion 5, and the epJSON schema itself for assertions 6 and 7. Every
Tier 1 case is `truth = convention` and a failure is not automatically a port bug. Read the rule
first.

## Case taxonomy

Cases are grouped by the hazard each one pins, not by feature area.

| Tag | Pins |
| --- | ---- |
| `positional` | Trailing unset fields, with and without a following extensible group |
| `naming` | Blank name against absent name, synthetic key generation, collision with a real name |
| `extensible` | Empty groups, partial groups, wrapper keys, single against multiple |
| `numeric` | autosize, autocalculate, scientific notation, integer-typed fields, zero |
| `types` | Unknown object types, case-variant type names (`ZONE` against `Zone`), and the collection a caller reaches when naming one |
| `references` | Dangling, self-referential, case-insensitive name matching |
| `versions` | At least one case per supported version, including `Version, 9.0` mapping to schema 9.0.1 |
| `encoding` | latin-1 high bytes in values and comments, UTF-8 in object names |
| `malformed` | Missing semicolon, truncated object, stray comment. Diagnostics only |
| `tier1` | The capabilities ported into the JavaScript library under the API unification: validation, type introspection, documentation addresses (FR-023) |

Cases are not invented from the specification. The initial set came from running both libraries and
`ConvertInputFormat` across the full EnergyPlus example set, recording every three-way disagreement,
and hand-curating a minimal reproducer per distinct disagreement. Hand-written cases fill the
taxonomy's remaining gaps afterwards, never before.

## Regenerating expectations

Maintainer task, and the only step that needs EnergyPlus:

```bash
tools/regenerate.sh
```

It runs `ConvertInputFormat -f epJSON -o expected/ cases/<id>/input.idf` over every case, skips
versions it cannot find locally, and reports which it skipped. A full set of EnergyPlus installs is
roughly 13.6 GB, which is exactly why CI never does this.

Note that `ConvertInputFormat` validates before it converts, so most cases carry `Building` and
`GlobalGeometryRules` even when testing something unrelated to either. The `tier1` cases do not:
they have no oracle, so nothing needs satisfying but the schema, and carrying inert objects would
have added them to every type description and every documentation address the case compares.

The Tier 1 expectations are drafted by a different tool, and it is a typing aid rather than an
authority:

```bash
tools/seed_tier1.py --library ../idfkit <case-id>
```

It writes the three `expected.*.json` files from the Python library. Read its header before using
it. The output is a draft that a maintainer must check against the rule that governs it, and
`regenerate.sh`'s prohibition on copying an expectation out of a library still holds for every
assertion that has an oracle.

## Levels and pinning

A level is an immutable git tag, `conformance-YYYY.N`. Each library declares the level it passes,
from one value read by both its CI job and its release check, so the declaration and the pin cannot
diverge:

- Python: `[tool.idfkit.conformance] level` in `pyproject.toml`.
- JavaScript: `idfkit.conformance` in `packages/core/package.json`.

Neither library exposes that value at runtime yet. `idfkit.CONFORMANCE_LEVEL` and the exported
`CONFORMANCE_LEVEL` constant are specified and not written, so a caller who wants to know which
level a build claims has to read the config file the way CI does. An earlier version of this
section described them as though they existed, which is the failure this corpus is here to catch,
committed in its own README.

The two libraries release on independent schedules. Matching version numbers must never be read as
agreement. The declared level is the claim, and it is the stronger claim precisely because it is
tested.

## Contributing

Changes to `cases/`, `known-divergence.toml`, and `governance/` require review from a maintainer of
the other language. A case that only one language's maintainer has read is a case that encodes one
language's assumptions.

Every case must record, in `case.toml`, **why** it exists: the hazard it pins, in prose. A case
whose reason is unrecorded cannot be maintained, because nobody later can tell a deliberate
expectation from a frozen accident.
