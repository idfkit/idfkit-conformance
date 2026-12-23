# Comparison rules

**Normative.** This file is the single written source that `runners/compare.py` and
`runners/compare.mjs` implement. Each comparator must be readable as a direct transcription of the
sections below, in the same order, using the same names. Neither comparator may decide anything this
file leaves unstated: if a case raises a question the rules do not answer, amend this file first and
change both comparators in the same change.

This is where the suite earns its keep. Getting the rules wrong produces either noise, which trains
maintainers to ignore the suite, or false confidence, which is worse.

## Vocabulary

| Term | Meaning |
| ---- | ------- |
| **left** | The value produced by the library under test |
| **right** | The expectation: `expected.epJSON` in assertion 2, the original parsed document in assertion 3, and the matching `expected.*.json` in assertions 5 to 7 |
| **difference** | One reported disagreement, with a path, a kind, and both values |
| **path** | The location of a difference inside the compared value (see [Reporting](#reporting)) |

Left and right are fixed, never swapped. A report saying a key is missing therefore always means the
library omitted it, and never the reverse.

## The rules

| Rule | Contract |
| ---- | -------- |
| Values, not text | Compare parsed JSON values. Never compare JSON text |
| Numbers | Relative tolerance 1e-12. Integer against float is **not** a difference. epJSON has one number type |
| Object key order | Not compared. JSON objects are unordered |
| IDF field order | Compared, but only in assertion 3, where it matters |
| Strings | Case-sensitive. Both libraries claim to preserve as-written casing, so any disagreement is a finding, not noise |
| Encoding | The library decodes the input. The runner writes UTF-8 |
| Collections | Unordered collections are compared unordered (FR-016) |

Each rule is stated in full below, with its reason. The reasons are part of the contract: a
comparator that satisfies the letter of a rule while defeating its reason is wrong.

### 1. Compare parsed JSON values, never JSON text

Parse both sides into in-memory values first, then compare the values. Never compare the two
documents as strings, never compare pretty-printed or re-serialized forms, never shell out to a
textual diff, and never canonicalize by serializing with sorted keys and comparing the result.

**Reason, concretely.** One fixture in the corpus today yields `0.0 / 3.0 / 1e-05` from Python and
`0 / 3 / 0.00001` from JavaScript. That is one JSON number and two JSON texts: every pair is the
same value, and every pair differs as text. A textual diff reports three differences where there are
none, and the real finding in that same file gets buried under float repr noise. The suite exists to
surface real findings, so anything that generates noise at this volume defeats it.

The corollary matters as much: a comparator that is textual anywhere is textual everywhere. Do not
compare a nested subtree by serializing it, not even for a fast path or a cheap hash.

**One bounded exception, and its boundary.** Assertion 9, `preserved-text`, compares bytes. It is
permitted to because it compares a library's output to that same library's own input, and never to
the other library's output. The reason above has no purchase on that comparison: it is about two
libraries rendering one value as two texts, and this assertion's whole content is that nothing was
re-rendered, so no notation is generated to disagree about. The corollary stands unchanged for
every comparison between the two libraries, which is every other assertion in this file. A
comparator may be textual in that direction only, and a second textual comparison requires a second
direction to be stated here first.

The boundary is a **direction**, not an assertion number, deliberately. An exception keyed to
"assertion 9" invites the next byte comparison to be added by precedent. An exception keyed to a
direction cannot be extended without writing down the new direction and defending it.

### 2. Numbers

epJSON has one number type. Python distinguishes `int` from `float`, JavaScript has neither
distinction nor a way to express it in JSON, and `ConvertInputFormat` emits whichever the schema
type implies. None of that is a claim about the model, so none of it is a difference.

Two numbers `a` and `b` are equal when:

1. `a == b` exactly, which covers integer against float (`3` equals `3.0`) and zero against zero, or
2. `abs(a - b) <= 1e-12 * max(abs(a), abs(b))`.

Otherwise they differ.

Details, all normative:

- **The tolerance is relative only. There is no absolute floor.** Exact zero is equal only to exact
  zero. An absolute epsilon would make a genuine zero-against-nonzero disagreement invisible, and
  that disagreement is exactly what the `numeric` and `positional` cases pin: an unset field read as
  `0` instead of omitted is a real bug, not rounding.
- **A boolean is not a number.** `true` against `1` is a difference. JSON keeps them distinct and so
  does the schema.
- **A numeric string is not a number.** `"3"` against `3` is a difference, and an important one: a
  field typed as numeric that one library leaves as text is a parse bug, and `autosize` cases live
  next door to this.
- **NaN and the infinities are always differences**, including NaN against NaN. JSON cannot carry
  them, so one reaching the comparator is itself the finding and must be reported, not silently
  compared away.
- Compare in the language's native double precision. Do not round, quantize, or format either side
  before comparing.

### 3. Object key order is not compared

JSON objects are unordered. Compare two objects as key sets plus per-key values:

- Every key on the left must be present on the right, and the reverse.
- A key present on one side and absent on the other is a difference, whatever its value.
- **Absent is not `null`.** A key present with value `null` against a key that is absent is a
  difference, because in epJSON an omitted field and a field set to nothing are different documents,
  and telling them apart is the point of the `positional` and `naming` cases.
- Key comparison is exact and case-sensitive, under rule 5.

**Reason.** Neither library promises a key order in its epJSON output, and `ConvertInputFormat`
emits its own. Comparing order would fail every case for a property nobody claims.

### 4. IDF field order is compared, but only in assertion 3

Assertions 1 and 2 operate on epJSON, where a field is a named key and its order is not observable.
Rule 3 applies there in full.

Assertion 3 compares two parsed documents, and a parsed document retains, per object, the sequence
of its fields as written. That sequence **is** compared, position by position, including trailing
unset fields and the boundaries of extensible groups.

**Reason.** IDF fields are positional: reordering them silently changes the model. Nothing else in
the suite catches a round trip that emits the right values in the wrong slots, because epJSON has
already thrown the ordering away. Comparing that order in assertion 2 instead would test the
oracle's key order, which is not a claim either library makes.

### 5. Strings are case-sensitive

Compare strings as exact sequences of scalar values. No case folding, no trimming, no collapsing of
internal whitespace, no Unicode normalization, no normalization of line endings inside a value.

**Reason.** Both libraries claim to preserve as-written casing. When they disagree on the casing of
a name, a type, or a comment, one of them has broken that claim, so the disagreement is a finding
and must be reported rather than absorbed. Case-insensitive **reference resolution** is a separate
matter, pinned by the `references` cases, and it is tested through the resolved values, never by
loosening this comparison.

Normalization is omitted because neither library may do it: a value keeps the code points its file
holds. No input in the corpus holds a combining sequence. A comparator that normalizes would hide
the case where one library re-encodes a value and the other does not.

### 6. The library decodes an IDF, and what the runner writes is UTF-8

- `input.idf` is handed to the library as a path, with **no encoding named**. How to decode it is the
  library's decision, and part of what the corpus tests.
- An IDF written during assertion 3 is written as **UTF-8**, and the library decodes it as it does any
  other.
- The source text of the preserved-text assertion is decoded as UTF-8, or as **latin-1**
  (ISO-8859-1) when its bytes are not valid UTF-8. A UTF-8 byte-order mark is dropped, as it is no
  part of the text. The runner decides this from the bytes and does not ask the library, so a library
  that decodes the file otherwise shows a difference.
- `expected.epJSON`, `expected.diag.json`, `manifest.json`, and every other JSON file are UTF-8, as
  JSON requires.

Never let a platform default decide.

**Reason.** EnergyPlus reads an IDF as UTF-8. Every release from 8.9.0 to 26.2.0 runs a model with
`Zürich` in its object names in UTF-8, and stops on the same model in latin-1. The rule used to fix
latin-1 for every read, which overrode the library's own decoding: the Python library had read UTF-8
correctly since [idfkit#343](https://github.com/idfkit/idfkit/pull/343), and the corpus went on
reporting it as broken. The reason latin-1 was chosen still holds for the fallback: it fails on no
byte sequence, so a file that is not valid UTF-8 shows up as a value difference and does not crash
the comparison.

**JavaScript exception.** `run.mjs` still decodes and writes every IDF as latin-1, with
`readFileSync(path).toString('latin1')` and `Buffer.from(text, 'latin1')`. `parseIdf` in
`@idfkit/core` takes text and not a path, so decoding UTF-8 in the runner would turn
`encoding-utf8-object-name` green whatever the library's own file reader does. The runner changes
with [idfkit-js#11](https://github.com/idfkit/idfkit-js/issues/11), and this exception goes with it.

### 7. Unordered collections are compared unordered

A collection is compared unordered only when the structure that produced it has no defined order.
Today exactly three do:

1. **Object key sets** (rule 3).
2. **The assertion 4 diagnostic collection**, compared as an unordered multiset of
   `(code, line, typeName)` tuples, once assertion 4 ships.
3. **The assertion 5 finding collection**, compared as an unordered multiset of
   `(object_type, object_name, field, code, severity)` tuples. Validation returns findings in three
   arrays split by severity, and neither library promises an order within one; a library that
   visited object types in a different order would otherwise fail every validation case for a
   property nobody claims.

Everything else, in particular **every JSON array**, is ordered and compared index by index: epJSON
extensible groups are arrays whose order is the field order, and losing it is a bug.

Unordered comparison is a multiset comparison, not a set comparison: a duplicated element is a
difference. Pair elements by exact equality of the whole tuple, so no tolerance is involved and the
pairing is unambiguous. Unmatched elements on either side are reported individually under rule 3's
missing and extra kinds.

**Reason.** Adding a third unordered collection by guess is how the two comparators drift apart
while both stay green. Extending this list is an amendment to this file, made before either
comparator changes.

### 8. A byte comparison reports an offset and a window, never a whole file

Assertion 9 alone compares text, on the terms rule 1's exception sets. This rule states how it
reports, so that the one textual comparator in this file cannot fall back on the shape of a diff.

A comparison of two texts reports, for each differing region:

- the **offset** of the first differing byte in that region, counted from the start of the text;
- the **line and column** that offset falls on, both counting from one, by the same convention
  every other position in this corpus uses;
- a **bounded window** of each side around the offset, at most 80 characters, with the window's own
  start offset so a reader can place it.

It never prints either text whole, and it never emits a line diff.

**Reason.** This assertion's failures are one character wide by nature: a lost trailing newline, a
`3.000` come back as `3`, a line ending translated. A diff of two 600 KB files is not a finding a
maintainer can act on, and printing one hides the single character that is actually wrong inside
everything that is right.

`--max-differences` bounds this comparator as it bounds every other, counting **differing regions**
rather than differing characters. Two texts that diverge completely from offset zero are one region,
not six hundred thousand differences.

A case declaring operations narrows what is compared rather than how it reports: the regions of the
objects those operations touched are excluded from the comparison, because their text is the
library's ordinary formatting and legitimately differs between the two. Everything outside them is
compared as above. A runner that cannot determine a touched object's extent reports an error rather
than a pass.

## Reporting

The comparator returns **every** difference it finds, not the first. The runner may truncate what it
prints, and must print the total count when it does.

The order of the returned differences is deterministic and identical in both implementations:
document order of the left side, and where a difference concerns keys absent from the left, the keys
are visited sorted by code point. Two comparators whose output cannot be diffed against each other
are two comparators nobody can reconcile.

Each difference carries a **path**, written as an RFC 6901 JSON Pointer against the compared value:
segments separated by `/`, array indices as decimal, `~` escaped as `~0` and `/` as `~1`. An object
type and an object name are ordinary segments, so a difference inside a zone reads
`/Zone/Zone 1/ceiling_height`.

| Kind | Meaning |
| ---- | ------- |
| `value` | Both sides have a value at the path and they differ under the rules above |
| `type` | The JSON types at the path differ, for example number against string |
| `missing` | The path exists on the right and not on the left: the library omitted it |
| `extra` | The path exists on the left and not on the right: the library invented it |
| `length` | Two ordered arrays have different lengths |
| `unmatched` | An element of an unordered collection has no partner on the other side |

Every difference reports both values verbatim as parsed, never reformatted, so the exit contract's
"the differing value" is the value the library actually produced.

## The assertions

| # | Assertion | Ships |
| - | --------- | ----- |
| 1 | Parse outcome matches the declared expectation, that is it succeeds, or fails with diagnostics | now |
| 2 | Canonical epJSON of the parsed document equals `expected.epJSON` | now |
| 3 | Round trip: re-parsing the library's own IDF output deep-equals the original document | now |
| 4 | Diagnostics match `expected.diag.json` as an unordered multiset of `(code, line, typeName)`, never on message text | now |
| 5 | Validation findings match `expected.validation.json` as an unordered multiset, never on message text | now |
| 6 | Type descriptions match `expected.introspection.json` | now |
| 7 | Documentation addresses match `expected.docs-url.json` | now |
| 8 | Collection lookups by object type name match `expected.type-lookup.json` | now |
| 9 | Preserved text: a preserving write of the case's own source text equals that source text, byte for byte | now |

Rules 1, 2, 3, 5, 6, and 7 apply to assertions 2 and 3. Rule 4 applies to assertion 3 only.
Assertion 1 compares an outcome, not a value, and uses no rule but rule 6 for reading the input.
Assertions 5 to 7 are governed by [The Tier 1 assertions](#the-tier-1-assertions) below, and by
every rule except rule 4: they compare values that have no IDF field order. Assertion 8 is
governed by [Assertion 8: type lookup](#assertion-8-type-lookup) below.

Assertion 9 is governed by rule 1's bounded exception and by rule 8, and by no other rule here:
it compares text rather than values, so the rules about numbers, key order, field order and
unordered collections have nothing to compare. Rule 6 still applies to reading the input, as it
does everywhere. It is **not** assertion 3 under another name: assertion 3 re-reads a library's own
output and compares documents, saying nothing about the bytes in between, and it writes with
preservation explicitly OFF because the lossless path would otherwise echo the source back and make
it trivially true. Assertion 9 is that echo, asserted deliberately. The two must not be merged and
their names must not invite it.

Assertions 1 to 3 needed no changes inside either library, which is why they shipped first.
Assertion 4 did need changes, which is why it was deferred: `ParseDiagnostic` in JavaScript carried
free-text `message`, `line` and `typeName` with no code, and Python raised typed exceptions
instead. Feature 002 made both sides carry a `code` from the table below, additively, and the
assertion now ships.

Assertion 4 compares on `(code, line, typeName)` and never on message text, because message wording
is a presentation choice each library is free to improve. Pinning it would turn every wording
improvement into a conformance failure, and the suite would be edited to match rather than believed.

### Shared code vocabulary

Derived from Python's existing exception hierarchy by stripping the suffix, so neither language has
to invent a vocabulary and the mapping stays mechanical:

| Python exception | Shared code |
| ---------------- | ----------- |
| `UnknownObjectTypeError` | `UnknownObjectType` |
| `InvalidFieldError` | `InvalidField` |
| `RangeError` | `Range` |
| `DuplicateObjectError` | `DuplicateObject` |
| `IDFParseError` | `ParseError` |
| `VersionMismatchError` | `VersionMismatch` |
| `UnsupportedVersionError` | `UnsupportedVersion` |
| `SchemaNotFoundError` | `SchemaNotFound` |

Codes are compared exactly, under rule 5. A diagnostic a library emits with no code, or with a code
outside this table, is a difference and not a near match.

### The two paths assertion 4 reads

Both libraries raise by default and both return findings when asked not to, so a finding reaches a
caller by one of two routes and the assertion reads whichever one the case is about.

| Expectation key | What is compared |
| --------------- | ---------------- |
| `diagnostics` | The findings from whichever path this input takes: what the error carried if the read failed, what the returning path gave if it did not |
| `recoverable` | The returning path, asked for explicitly, whatever a strict read of the input would have done |

`recoverable` exists because an input whose strict read fails never reaches the returning path
through `diagnostics`, and the returning path is half of what this assertion is for. A case that
wants both states both.

The multiset is unordered because the order findings are noticed in is an implementation detail of
the scan and neither library promises it. It is a multiset rather than a set because two skips of
the same type at different lines are two findings, and collapsing them would hide exactly the bug
this assertion exists to catch: Python's aggregate site used to reduce its findings to a `set` of
type names before reporting them, discarding every position it had.

## The Tier 1 assertions

Assertions 5 to 7 cover the three capabilities ported into `@idfkit/core` under this feature:
validation, type introspection, and documentation addresses. They exist because FR-023 asks for the
ported behaviour to be proven rather than assumed, and nothing in assertions 1 to 3 looks at any of
it.

### They have no oracle, and the corpus must say so

`ConvertInputFormat` converts a file. It does not validate one, does not describe a type, and does
not build a documentation address. There is therefore no external authority to rule on what
assertions 5 to 7 should produce, and every Tier 1 case is `truth = convention` and lives in the
manifest's `convention` section, where FR-020 keeps it from being read as external truth.

`convention` is the right bucket and its usual gloss is not. Elsewhere it means the two libraries
agreed and nobody outside them ruled. Here the expectation is derived from a written rule:
`validate.md` for assertion 5, and the epJSON schema itself for assertions 6 and 7. Inter-library
agreement is not what makes a Tier 1 expectation right, and `tier1-validation-anyof-branch-
constraints` exists because the two libraries agreed for months on an answer that was wrong.

The practical consequence: a Tier 1 case that fails is not automatically a port bug. Read the rule
first. If the rule says the expectation is wrong, amend `validate.md` and reseed, in that order.

### Serialization

Each Tier 1 assertion turns a library's output into a JSON value using the corpus vocabulary, then
compares it against the case's expectation under the rules above. The vocabulary is snake_case and
belongs to neither library: Python's attributes are already snake_case and TypeScript's are
camelCase, so a file written in either spelling would read as a transcript of that library rather
than as the corpus's own record.

An absent value is written as JSON `null`, in both languages, and every key is always present.
Rule 3's "absent is not `null`" then means what it should here: a key missing from a description is
a library that lost a member of its own type, and is a difference.

**Assertion 5, `expected.validation.json`.** Validate the parsed document with every check the
library enables by default, concatenate the error, warning and info arrays, and emit one entry per
finding:

```json
{ "findings": [
  { "object_type": "ZoneList", "object_name": "Both Zones",
    "field": "zone_name", "code": "E009", "severity": "error" } ] }
```

`field` is `null` for a finding about the object rather than one of its fields. `object_name` is the
empty string for an object whose type declares no name field; it is never the synthetic `<Type> N`
key that epJSON uses, because a finding names an object and not an epJSON key. Compared as an
unordered multiset under rule 7.

`message` is not serialized and is never compared, for the reason assertion 4 gives: wording is a
presentation choice each library is free to improve. It is also already known to differ. Python
renders one finding as `Value -5.0 is below minimum 0.0` and JavaScript as `Value -5 is below
minimum 0`, because one runtime distinguishes int from float and the other has no way to. Both are
correct.

**Assertion 6, `expected.introspection.json`.** Describe every object type present in the parsed
document, keyed by type name:

```json
{ "object_types": { "Zone": {
  "obj_type": "Zone", "memo": "...", "has_name": true,
  "is_extensible": false, "extensible_size": null, "required_fields": [],
  "fields": [ { "name": "x_origin", "field_type": "number", "required": false,
                "default": 0.0, "units": "m", "enum_values": null,
                "minimum": null, "maximum": null,
                "exclusive_minimum": null, "exclusive_maximum": null,
                "note": null, "is_reference": false, "object_list": null } ] } } }
```

Field entries stay in schema order, which is an ordered array under rule 7. `field_type` for an
`anyOf` field is the pipe-delimited union in declaration order, `"number|string"`.
`exclusive_minimum` and `exclusive_maximum` carry whatever the schema declares, which is a boolean
on 8.9.0 through 9.5.0 and a number from 9.6.0; see `validate.md`. Rule 2 makes `1` and `1.0` the
same value, which is what lets `extensible_size` agree across the two runtimes.

**Assertion 7, `expected.docs-url.json`.** Build the best documentation address for every object
type present in the parsed document, keyed by type name:

```json
{ "object_types": { "Zone": {
  "url": "https://docs.idfkit.com/v26.1/io-reference/overview/group-thermal-zone-description-geometry/#zone",
  "doc_set": "io-reference", "version": "v26.1", "label": "Zone — I/O Reference" } } }
```

`null` where the library builds no address. The document's own version supplies the version segment,
never a constant. Compared under rule 5, so the label's dash and spacing are part of the contract.

## Assertion 8: type lookup

Assertion 8 asks a question the other seven do not. They ask what a library made of a file.
This one asks what a library returns when a **caller** names an object type, which is the only
place the two libraries disagreed silently and in opposite directions: `d["zone"]` was empty in
Python while `doc.all('zone')` returned every zone in TypeScript, on the same parsed document.

It has no oracle. `ConvertInputFormat` converts a file and has no collection accessor to rule on.
What rules instead is EnergyPlus's own treatment of object type names, which is case-insensitive:
`ZONE`, `zone` and `Zone` name one type, so they must reach one collection.

**`expected.type-lookup.json`.** The keys of `lookups` are the spellings the case exercises, and
the runner queries exactly those and invents none:

```json
{
  "lookups": {
    "Zone": { "names": ["Zone A", "Zone B"], "present": true },
    "zone": { "names": ["Zone A", "Zone B"], "present": true },
    "Zoen": { "names": [], "present": false }
  },
  "object_types_after": ["ScheduleTypeLimits", "Version", "Zone"]
}
```

`names` is what the collection accessor returned, in order: `document[type]` in Python,
`document.all(type)` in JavaScript. It is an array, so rule 7 compares it index by index, which
makes the order part of the contract as well as the membership.

`present` is the membership test, `type in document` and `document.has(type)`. It is recorded
separately from `names` so that a library whose membership test disagrees with its accessor fails
here rather than agreeing by halves.

A name in no schema is empty and `false`, and never an error. That is a decision rather than a
discovery, and the case that carries it records the reasoning: a membership test must answer
rather than raise, a Python document may carry no schema and then nothing can tell a typo from a
valid type, and callers already probe by testing for emptiness. The typo is caught on the paths
that write, where both libraries reject a type in no schema, which is what assertion 1 pins in
`types-unknown-object-type`.

`object_types_after` is the document's type list, sorted, taken **after** every query has run. It
is what makes a read that mutates the document a finding. Both libraries used to file an empty
collection under whatever name was asked for, so probing three misspellings left three keys
behind. It is sorted because assertions 2 and 3 already compare the order of a document's types;
what this adds is the set.

### Seeding a Tier 1 expectation

`tools/seed_tier1.py` writes these files from the Python library. It is a typing aid and nothing
more: the output is a draft that a maintainer must read against the governing rule before
committing, and `regenerate.sh`'s prohibition on copying an expectation out of a library still holds
for every assertion that has an oracle. Seeding from Python and then running the JavaScript runner
checks that the port is faithful, which is a different question from whether the expectation is
right, and the second question is the one to answer first.
