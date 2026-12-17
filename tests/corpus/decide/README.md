# Decide corpus

Counterexamples for the interpreter: runs so far, each with the commands that the semantics of the specification give for it. The interpreter is a function from the manifests and the history of a run to a list of commands, so an entry needs nothing else. The entries concentrate on what is easy to get wrong: the rounding and the limits of retry delays, a timeout and a result that race each other in both orders, stale events, cancellation inside nested `map` and `parallel` steps, the resumption of an agent step without repeating a call, approvals that a policy inserts, idempotency keys, reduced histories, values read across nested scopes, a step visited again, and an expression that fails at each place where one is evaluated.

## Format

Each file is a YAML document with one member, `entries`, a list of entries, and holds the entries of one topic: a file named after a step kind holds the entries about that kind, and `run`, `errors`, `retry`, `timeout` and `cancellation` those about the rules that all kinds share. An entry has these members and no others:

| Member | Required | Meaning |
| --- | --- | --- |
| `id` | yes | The identifier of the entry, unique in the corpus, in kebab-case: `decide-` and what the entry shows. |
| `rules` | yes | The identifiers of the rules that decide the commands, as the specification writes them, the most important first: rules of `semantics/interpreter.md` and of the chapters under `semantics/steps/`, and, where an identifier, a key or the validity of a history matters, of `semantics/events.md`. |
| `reason` | yes | One sentence that says why the commands follow from the rules. |
| `given` | yes | `manifests`, a map from the name of each manifest to its content, and `history`, the events of the run in order, both as in a decide case of the specification's conformance suite. |
| `expect` | yes | `commands`, the complete list of the commands the interpreter must return, matched exactly and in order. An empty list means that it must return none. |

Every world is small: it holds only the steps that the rules need, and every manifest belongs to one package, `lab`, because an entry has no packages to resolve references across. A history that goes on through several reactions holds, after each external event, the events of the commands that the interpreter returns for it; so every prefix of a history that ends with an external event is one more check that a test may make. The one exception is the history of `decide-run-ended-and-reduced`, whose values payload capture has reduced.

Every history satisfies the rules of `semantics/events.md`, and every event and every command its schema. The times are those of an engine whose clock moves on by a second between external events, and to the `fireAt` of a timer when it fires; no command depends on them.

The files use only the part of YAML on which YAML 1.1 and YAML 1.2 read the same data: every string that one of them would read as another type, such as a timestamp or the name `n`, is quoted.

[`tests/unit/test_decide_corpus_format.py`](../../unit/test_decide_corpus_format.py) checks the corpus itself: that every file is readable and every entry has the members above in the right shape, that ids are unique, that every rule is one the specification has, that every manifest, event and command is valid under its published schema, that the sequences and causes of a history are in order, that every pin and digest is that of a manifest of the entry, and that the corpus holds at least 60 entries, at least 3 that cite the rules of each step kind and at least 1 for each other group of rules of the interpreter. It decides nothing.

## Provenance

Every entry was written from the specification, version 0.2.0 (`semantics/`, `docs/`, `profiles/` and the schemas under `schemas/`), with the meaning of `given` and `expect` taken from the description of a decide case, without reading the code of this engine. No entry is a copy of a conformance case or an example of the specification. The commands were written by hand from the rules an entry cites and then compared with those of a second reading of the same text, a throw-away interpreter that is not part of this repository; every difference was settled by the text. That independence is the purpose of the corpus: it is a check on the engine that the engine's code did not shape.

### How the digests were made

The digests in the pins are the content digests of `docs/versioning.md`: the SHA-256 of the canonical JSON (RFC 8785) of an object with the members `files`, the digests of the files the manifest refers to, and `manifest`, its content. They were computed with a small script written from that chapter, which reproduces the three worked examples that the chapter gives, canonical text and digest. No manifest of the corpus refers to a file — a code skill names a published artifact, and an agent holds its instructions — so `files` is always the empty object. Changing a manifest changes its digest, and with it every pin; the test above recomputes them and names the manifest that no longer matches.

## What has no entry

A result that the text leaves undecided has no entry; the corpus does not invent one. In version 0.2.0 these are:

- a `map` or `parallel` step of which two items or branches end in the same reaction: whether the second has already completed when the first completion is reacted to is not said, and the cause and the place of the join depend on it;
- a `map` step with a `timeout` and an empty list, for which I-ENTER-3 starts no timer and I-MAP-1 starts one;
- a `subprocess` step whose child run would have an identifier that is too long, for which the members of `schedule-step` are not given;
- an escalation whose assignees cannot be evaluated or are no principals, and an answer of `onTimeout` that cannot be evaluated;
- a `set` step that assigns the value of an absent optional field;
- an error whose message evaluates to the empty string, and a refusal whose reason is empty, which the schema of errors does not allow as a message.

Some rules have no entry of their own because no pair of a history and its commands shows them, or not in a small world: the rules for engines and for every entry alike (I-DECIDE-2, I-DECIDE-3, I-DECIDE-6, I-STATE-1, I-RUN-1), the conversation that a model is given (I-AGENT-2), the loop limit, which takes a thousand visits (I-REACT-5), and the limits of the lengths of identifiers (I-REACT-6).

## When the corpus and the engine disagree

A disagreement between an entry and the engine is triaged in one of three ways:

1. **An engine defect.** The engine's commands depart from the specification. The engine is fixed; the entry stays as it is.
2. **A specification defect.** The specification is wrong, unclear or contradictory on the point. It is reported to the specification with the entry that shows it, and the entry follows the corrected text.
3. **A corpus error.** The entry misreads the specification. The entry is corrected, and its `reason` says what was wrong and why the new commands are the right ones.

An entry is never removed or changed to make the engine pass.
