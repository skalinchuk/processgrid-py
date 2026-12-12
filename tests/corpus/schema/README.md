# Schema diagnostics corpus

Counterexamples for the diagnostics of a manifest that violates its schema: invalid manifests, each wrong in exactly one way, with the diagnostics that the specification fixes for them, by code and pointer. A checker that validates a manifest against the schema of its kind must reduce the errors of a JSON Schema validator to the codes of the area `S` at fixed locations, and must check the rules of the type profile that its meta-schema cannot express at every type position; these entries pin down the code and the location of each.

## Format

Each file is a YAML document with one member, `entries`, a list of entries. The files group the entries by where the mistake is: `envelope-and-spec.yaml` (the envelope, the metadata and the spec of a process), `steps.yaml` (the steps and their members), `type-positions.yaml` (a type that its meta-schema rejects) and `profile-rules.yaml` (a type that its meta-schema accepts and a rule of the type profile rejects). An entry has these members and no others:

| Member | Required | Meaning |
| --- | --- | --- |
| `id` | yes | The identifier of the entry, unique in the corpus, in kebab-case, beginning with `schema-`. |
| `manifest` | yes | The manifest, as the JSON data its YAML stands for. It is checked alone, without an environment, a registry or the files of a package, so it is the one document of the set and its diagnostics carry no `source`. |
| `diagnostics` | yes | Every diagnostic that checking the manifest reports, none left out: each with its `code` and its `pointer` into the manifest and, for a `PGS019` whose shape the specification fixes, its `expected`. |
| `section` | yes | The section of the specification that fixes the code and the location: `file`, the path of the chapter in the specification, and `heading`, the heading of the section as written there. |
| `reason` | yes | One sentence that says why the diagnostic follows from that section. |

The code of a violation of a schema is the code that the specification's `schemas/common/schema-diagnostics.json` gives the keyword that fails. Every manifest is valid apart from its one mistake, so that no other rule reports anything: a manifest that violates its schema takes part in no other rule, and a type that is not a profile schema is not used by the rules that would read it. The files use only the part of YAML on which YAML 1.1 and YAML 1.2 read the same data.

[`tests/unit/test_schema_corpus.py`](../../unit/test_schema_corpus.py) checks the corpus itself: that every file is readable and every entry has the members above, that every code is one of the codes the corpus may expect, that every pointer addresses a value of its manifest, that ids are unique, that every `section` is one of the sections it lists, and that the corpus holds at least 40 entries. It does not validate any manifest.

## Provenance

Every entry was written from the named section of the specification, version 0.2.0 (`docs/conventions.md`, `docs/diagnostics.md`, `docs/validation.md`, `profiles/README.md` and the schemas under `schemas/`), without reading the code of this engine, and none is a copy of an example or a conformance case of the specification. That independence is the purpose of the corpus: it is a check on the engine that the engine's code did not shape. A mistake whose code or location the text leaves undecided has no entry; the corpus does not invent one. So the corpus holds no entry for a member that a closed object does not allow, a key that `propertyNames` rejects, a value that fails two keywords at once, or a union that is not discriminated by a member, because the chapters named above do not fix their location.

## When the corpus and the engine disagree

A disagreement between an entry and the engine is triaged in one of three ways:

1. **An engine defect.** The engine's diagnostics depart from the specification. The engine is fixed; the entry stays as it is.
2. **A specification defect.** The specification is wrong, unclear or contradictory on the point. It is reported to the specification with the entry that shows it, and the entry follows the corrected text.
3. **A corpus error.** The entry misreads the specification. The entry is corrected, and its `reason` says what was wrong and why the new diagnostic is the right one.

An entry is never removed or changed to make the engine pass.
