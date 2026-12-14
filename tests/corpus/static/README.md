# Static-rule corpus

Counterexamples for the static rules of the specification: worlds of manifests, each with the verdict that the catalogue of static validation gives for it. For every rule that data can exercise the corpus holds worlds that break the rule, and near-misses — worlds one step away from breaking it — that must produce no diagnostic of that rule. A checker that validates manifests statically must report exactly the diagnostics an entry expects, by code, pointer, source and severity.

## Format

Each file is a YAML document with one member, `entries`, a list of entries, and holds the entries of one section of the catalogue of `docs/validation.md`: the file is named after the heading of the section. An entry has these members and no others:

| Member | Required | Meaning |
| --- | --- | --- |
| `id` | yes | The identifier of the entry, unique in the corpus, in kebab-case: `static-`, the code of its rule in lower case, and what the world shows. A near-miss has `near` after the code. |
| `rule` | yes | The `PGV` code that the entry exercises. |
| `section` | yes | The section of the specification that gives the verdict: `file`, the path of the chapter in the specification, and `heading`, the heading of the section as written there. |
| `reason` | yes | One sentence that says why the verdict follows from the rule. |
| `given` | yes | The world, exactly as the `given` of a validation case of the specification's conformance suite: `manifests`, a map from the name of each manifest to its content, and, only where the rule needs them, `files` (the files of the packages, the context **P**), `environment` (the context **E**), `registry` (the context **R**) and `now`. A context that an entry leaves out is not given, so the rules that need it are not checked. |
| `expect` | yes | The verdict, exactly as the `expect` of a validation case: `outcome`, `valid` or `invalid`; `diagnostics`, every diagnostic that must be reported, each with its `code`, `pointer`, `source` and `severity`; and `additionalDiagnostics: allowed` where the specification leaves further diagnostics of the world open, which the `reason` then names. |

An entry whose `expect.diagnostics` hold a diagnostic of its `rule` is a **counterexample**; any other entry is a **near-miss**. A near-miss is valid, or names the only diagnostics of other rules that its world produces. A warning does not make a world invalid: a counterexample of a warning rule has the outcome `valid`.

Every world is minimal: it holds only the manifests the rule needs, and each of them is otherwise valid, so that the expected diagnostics are the whole verdict. Where a world could produce a diagnostic that the specification does not decide, the entry allows additional diagnostics and its `reason` says which. The manifests of a world are valid under the schemas of their kinds. Some worlds need a skill that does nothing but exist; they use a prompt skill, whose only need is a connection of the type `model-provider` that no environment of the world has to bind, or a code skill of the runtime `python`. A world with a code skill assumes that the engine supports that runtime; the `reason` of such an entry says so, because [PGV091](#codes-without-an-entry) is engine-specific.

The files use only the part of YAML on which YAML 1.1 and YAML 1.2 read the same data: every string that YAML 1.2 would read as another type is quoted, and a number that must keep its exact value is written as it is meant. A file of `given.files` is a literal block scalar, so that its bytes are exactly the text of the block, which the digests of the lockfile entries depend on.

[`tests/unit/test_static_corpus_format.py`](../../unit/test_static_corpus_format.py) checks the corpus itself: that every file is readable and every entry has the members above in the right shape, that ids are unique and name their rule, that every rule is a code of the catalogue that data can reach, that every `section` is one of the headings it lists, that every diagnostic names a document of its world and a pointer into it with the severity its code has, that the outcome agrees with the severities, and that the corpus holds at least 110 counterexamples of at least 100 distinct rules and at least 40 near-misses. It does not validate any world.

## Provenance

Every entry was written from the named section of the specification, version 0.2.0 (`docs/validation.md`, the chapters on the kinds under `docs/manifests/`, `docs/diagnostics.md`, `docs/versioning.md`, `profiles/` and the schemas under `schemas/`), with the meaning of `given` and `expect` taken from the case format of the conformance suite, without reading the code of this engine. No entry is a copy of a conformance case or an example of the specification. That independence is the purpose of the corpus: it is a check on the engine that the engine's code did not shape. A world whose verdict the text leaves undecided has no entry; the corpus does not invent one.

## Codes without an entry

- `PGV022`, `PGV042`, `PGV091` and `PGV095` need the context **N**, what an engine itself supports. Their outcome differs from engine to engine, and no data can give that context, so no entry exercises them.
- `PGV087` has no entry because the catalogue reports it at "the `id`" without saying which of the elements that share an identifier, while `PGV029` reports every step that shares one.
- `PGV118` has no entry because the lengths it bounds are those of identifiers defined by the semantics of runs, which this corpus does not draw on.

## When the corpus and the engine disagree

A disagreement between an entry and the engine is triaged in one of three ways:

1. **An engine defect.** The engine's diagnostics depart from the specification. The engine is fixed; the entry stays as it is.
2. **A specification defect.** The specification is wrong, unclear or contradictory on the point. It is reported to the specification with the entry that shows it, and the entry follows the corrected text.
3. **A corpus error.** The entry misreads the specification. The entry is corrected, and its `reason` says what was wrong and why the new verdict is the right one.

An entry is never removed or changed to make the engine pass.
