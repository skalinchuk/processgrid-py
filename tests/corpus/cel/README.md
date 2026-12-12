# Expression corpus

Counterexamples for the expression profile: expressions with the typed values they read, each with the outcome that the specification's `profiles/expression-cel.md` and the CEL language definition it is based on give: a value with its schema, the code of a static error, or the code of an evaluation error. The entries are weighted to the edges where a plausible implementation goes wrong: `int` and `double` mixed, overflow of `int`, division by zero, code points counted by `size`, the indexes of `slice`, `has` on nested optional fields, macros over maps and the order of their keys, `null`, escapes in string literals, the dialect of patterns, and the limits of 4,096 code points and a depth of 32, at the limit and one past it.

## Format

Each file is a YAML document with one member, `entries`, a list of entries. The files group the entries by topic, one file per topic. An entry has these members and no others:

| Member | Required | Meaning |
| --- | --- | --- |
| `id` | yes | The identifier of the entry, unique in the corpus, in kebab-case, beginning with `cel-`. |
| `expression` | yes | The expression, given on its own: the text inside `${ … }`, without the delimiters. |
| `variables` | no | The scopes the expression reads, by name (`input`, `state`, `steps` or `trigger`), each with its `schema`, a profile schema, and its `value`, JSON data. A value may be left out only when the outcome is a static error, since the expression is then never evaluated. Without `variables` the expression reads no scope. |
| `expected` | yes | The outcome: `outcome: value` with the `value` as JSON data and its `type`, the [schema of the expression](#the-schema-of-a-value); `outcome: static-error` with the `code` of a syntax or type error, found before evaluation (`PGX001` to `PGX218`); or `outcome: evaluation-error` with the `code` of an evaluation error (`PGX301` to `PGX310`). |
| `section` | yes | The section of the specification that decides the outcome: `file`, the path of the chapter in the specification, and `heading`, the heading of the section as written there. |
| `reason` | yes | One sentence that says why the outcome follows from that section. |

### The schema of a value

`type` is the JSON Schema that the profile gives the value of the expression: the schema of the field for a plain path, the schema of the items for `filter`, a non-negative integer for a count, and otherwise the schema of the profile type without bounds. Where the profile writes a nullable type by adding `null` to `type`, the corpus writes it last, as in `[integer, "null"]`.

### YAML

The files use only the part of YAML on which YAML 1.1 and YAML 1.2 read the same data: a string that YAML 1.2 would read as a number, such as the text `1e+22`, is quoted, the string `null` is quoted, and no number is written in exponent form. An expression is a YAML string; the escapes of the expression language are inside it, so an expression written in single quotes in YAML holds its backslashes as they are, and one written in double quotes doubles them.

[`tests/unit/test_cel_corpus.py`](../../unit/test_cel_corpus.py) checks the corpus itself: that every file is readable and every entry has the members above in the right combination, that every code belongs to the stage of its outcome, that ids are unique and no two entries have the same expression and variables, that every `section` is one of the sections it lists, and that the corpus holds at least 150 entries, at least 40 of them errors. It does not evaluate any expression.

## Provenance

Every entry was written from the named section of the specification, version 0.2.0 (`profiles/expression-cel.md`, and the CEL language definition at `v0.26.0` where the profile defers to it), without reading the code of this engine, and none is a copy of a conformance case or an example of the specification. That independence is the purpose of the corpus: it is a check on the engine that the engine's code did not shape. An expression whose outcome the text leaves undecided has no entry; the corpus does not invent an outcome for it.

## When the corpus and the engine disagree

A disagreement between an entry and the engine is triaged in one of three ways:

1. **An engine defect.** The engine's outcome departs from the specification. The engine is fixed; the entry stays as it is.
2. **A specification defect.** The specification is wrong, unclear or contradictory on the point. It is reported to the specification with the entry that shows it, and the entry follows the corrected text.
3. **A corpus error.** The entry misreads the specification. The entry is corrected, and its `reason` says what was wrong and why the new outcome is the right one.

An entry is never removed or changed to make the engine pass.
