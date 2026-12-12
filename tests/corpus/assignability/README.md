# Assignability corpus

Counterexamples for the assignability of profile types: pairs of a source schema and a target schema, each with the verdict that the algorithm of the specification's `profiles/assignability.md` gives for it. A verifier compares the type that an edge produces with the type that receives it; these entries pin down what that comparison must answer, including the answers that a plausible but wrong comparison gets wrong: numbers compared in binary floating point, lengths counted in UTF-16 units, the dialect meanings of `.`, `$`, `\d` and `\s`, and the conservative cases in which the algorithm answers "not assignable" although every value of the source is valid against the target.

## Format

Each file is a YAML document with one member, `entries`, a list of entries. The files group the entries by topic: `numbers.yaml`, `strings.yaml`, `patterns.yaml`, `arrays.yaml`, `objects.yaml`, `unions-and-references.yaml`, `literals.yaml` and `conservative.yaml`. An entry has these members and no others:

| Member | Required | Meaning |
| --- | --- | --- |
| `id` | yes | The identifier of the entry, unique in the corpus, in kebab-case, beginning with `assign-`. |
| `source` | yes | The source schema: a profile schema that is the root of its own document, with its own `$defs` where it refers to definitions. |
| `target` | yes | The target schema, in the same form. |
| `verdict` | yes | `assignable` or `not-assignable`: the answer of the algorithm for the pair. |
| `counterexample` | with `not-assignable`, unless `conservative` | A JSON value that the source accepts and the target rejects. Its presence is what counts: the value `null` is a counterexample like any other. |
| `conservative` | no | `true` for a "not assignable" answer in one of the conservative cases or limits of the algorithm in which every value of the source is valid against the target; such an entry has no counterexample. |
| `notDecided` | no | `true` when the algorithm answers "not assignable" with a reason that begins "not decided": a repetition count above 200, a comparison nested more than 256 levels deep, or numbers split by a target union that the algorithm does not decide. Only with `not-assignable`. |
| `section` | yes | The section of the specification that decides the verdict: `file`, the path of the chapter in the specification, and `heading`, the heading of the section as written there. |
| `reason` | yes | One sentence that says why the verdict follows from that section. |

The schemas are written in YAML; read as JSON data they are profile schemas. The files use only the part of YAML on which YAML 1.1 and YAML 1.2 read the same data: `null` as a type name is quoted, and no number is written in exponent form.

[`tests/unit/test_assignability_corpus.py`](../../unit/test_assignability_corpus.py) checks the corpus itself: that every file is readable and every entry has the members above in the right combination, that ids and pairs are unique, that every `section` is one of the sections it lists, and that the totals reach their minimums: 60 pairs, 20 of each verdict, and 10 whose schemas hold a reference, a union or a pattern. It does not decide any pair.

## Provenance

Every entry was written from the named section of the specification, version 0.2.0 (`profiles/assignability.md` and `profiles/json-schema-profile.md`), without reading the code of this engine, and none is a copy of a test pair or an example of the specification. That independence is the purpose of the corpus: it is a check on the engine that the engine's code did not shape. A pair whose verdict the text leaves undecided has no entry; the corpus does not invent a verdict for it.

## When the corpus and the engine disagree

A disagreement between an entry and the engine is triaged in one of three ways:

1. **An engine defect.** The engine's verdict departs from the algorithm. The engine is fixed; the entry stays as it is.
2. **A specification defect.** The specification is wrong, unclear or contradictory on the point. It is reported to the specification with the entry that shows it, and the entry follows the corrected text.
3. **A corpus error.** The entry misreads the specification. The entry is corrected, and its `reason` says what was wrong and why the new verdict is the right one.

An entry is never removed or changed to make the engine pass.
