# Corpus

Data that tests check the engine against, and the tests that check the engine against it.

## The comparator corpus

[`comparator/`](comparator) holds counterexamples for the comparison of conformance results: pairs of an output that a conformance case expects and an output that an engine produced, each with the verdict that the comparison rules of the specification give for it. A runner compares what its engine produced with what a case expects; these entries pin down what that comparison must answer, including the answers that a plausible but wrong comparison gets wrong.

### Format

Each file is a YAML document with one member, `entries`, a list of entries. The files group related entries: `validation-*.yaml`, `expression-*.yaml` and `decide-*.yaml`, one file per topic. An entry has these members and no others:

| Member | Required | Meaning |
| --- | --- | --- |
| `id` | yes | The identifier of the entry, unique in the corpus, in kebab-case, beginning with its type and a hyphen. |
| `type` | yes | The case type: `validation`, `expression` or `decide`. |
| `given` | for `validation` | The part of the case's `given` that the verdict depends on, in the shape of the case format. A validation entry gives `given.manifests`, and `given.files` where a file takes part, because which document a diagnostic is about depends on the names and the number of the manifests and files together; the content of each manifest is `{}` and of each file a short text, since the verdict never depends on them. |
| `expected` | yes | The `expect` of the case, written exactly in the shape the case format gives for its type. |
| `actual` | yes | What the engine produced, in the shape of the `actual` of a failed entry of a result file: for `validation` the `outcome` and the reported `diagnostics`, each meant to be a diagnostic of the specification's diagnostic format (an entry whose reported output is deliberately not one has the verdict `fail`); for `expression` the `outcome` with the `value` and `type`, or with the `code` (or, where the engine reports several diagnostics for an error, with `diagnostics`, a list of objects each with its `code`); for `decide` the emitted `commands`. |
| `verdict` | yes | `pass` or `fail`: the outcome the comparison rules give for the pair. |
| `section` | yes | The heading of the section of the specification's `conformance/README.md` whose rules decide the verdict, as written in that document. |
| `reason` | yes | One sentence that says why the verdict follows from that section. |

The diagnostic codes are codes of the area `Z`, and the command types begin with `corpus.`: they are synthetic, because the comparison never depends on what a code or a command means. The files use only the part of YAML on which YAML 1.1 and YAML 1.2 read the same data: numbers in exponent form are written with a decimal point and a signed exponent (`1.0e+2`), and the string `null` as a type name is quoted.

[`tests/unit/test_comparator_corpus.py`](../unit/test_comparator_corpus.py) checks the corpus itself: that every file is readable and every entry has the members above in the right shape, that ids are unique, that every `section` is one of the headings it lists, and that the totals reach their minimums. It does not compare anything.

[`test_comparator_corpus.py`](test_comparator_corpus.py) in this directory compares: it reads every entry with the engine's own reader, so that numbers keep their exact value, hands `expected` and `actual` to the comparator of the conformance runner ([`scripts/conformance_compare.py`](../../scripts/conformance_compare.py)) and requires the entry's `verdict`. An entry whose disagreement is a specification defect is listed there, with the defect, as an expected failure; there is none.

### Provenance

Every entry was written from the named section of the specification's `conformance/README.md` (version 0.2.0, with its later clarifications of the comparison rules) alone, without reading the code of this engine. That independence is the purpose of the corpus: it is a check on the engine that the engine's code did not shape. A comparison that the specification leaves undecided has no entry; the corpus does not invent a verdict for it.

### When the corpus and the engine disagree

A disagreement between an entry and the engine is triaged in one of three ways:

1. **An engine defect.** The engine's comparison departs from the specification. The engine is fixed; the entry stays as it is.
2. **A specification defect.** The specification is wrong, unclear or contradictory on the point. It is reported to the specification with the entry that shows it, and the entry follows the corrected text.
3. **A corpus error.** The entry misreads the specification. The entry is corrected, and its `reason` says what was wrong and why the new verdict is the right one.

An entry is never removed or changed to make the engine pass.

## The assignability corpus

[`assignability/`](assignability) holds pairs of profile types, a source and a target, each with the verdict of the assignability algorithm of the specification and, for a pair that is not assignable, a value of the source that the target rejects or the conservative case that makes the answer "not assignable" although no such value exists. Its format, its provenance and the triage of a disagreement are in [its README](assignability/README.md).

## The schema diagnostics corpus

[`schema/`](schema) holds invalid manifests, each wrong in one way, with the code and the pointer of every diagnostic that the specification fixes for them: violations of the schema of their kind, of the meta-schema of the type profile at a type position, and of the rules of the type profile beyond its meta-schema. Its format, its provenance and the triage of a disagreement are in [its README](schema/README.md).

## The expression corpus

[`cel/`](cel) holds expressions with the typed values they read, each with the outcome that the expression profile of the specification gives: a value with its schema, the code of a static error or the code of an evaluation error. Its format, its provenance and the triage of a disagreement are in [its README](cel/README.md).

## Running the three corpora against the engine

[`test_corpora.py`](test_corpora.py) runs every entry of the assignability, schema diagnostics and expression corpora through the engine, read by the engine's own reader so that numbers keep their exact value: a pair is decided by assignability and a counterexample is validated against both sides; a manifest is validated against the schema of its kind and, when that finds nothing, checked at its type positions, and the diagnostics must be the entry's by code and pointer; an expression is checked and evaluated, and a value's type is compared with the entry's by assignability in both directions. An entry whose disagreement is a corpus error or a specification defect is listed there by id, with the text that decides it, as a strict expected failure; there is none.

## The static-rule corpus

[`static/`](static) holds worlds of manifests, each with the verdict that the catalogue of static validation gives for it. Its format, its provenance and the triage of a disagreement are in [its README](static/README.md). [`test_static_corpus.py`](test_static_corpus.py) makes every world a world of the validator exactly as the `given` of a validation case, validates it with every rule and compares the diagnostics with the entry's `expect` by the comparison of a validation case of the conformance runner: code, pointer, source and severity, and `additionalDiagnostics`. An entry whose disagreement is a specification defect is listed there by id, with the text that decides it, as a strict expected failure; there is none.

## The decide corpus

[`decide/`](decide) holds runs so far, each the manifests and the history of a run, with the complete list of commands that the semantics of the specification give for it. Its format, its provenance and the triage of a disagreement are in [its README](decide/README.md).
