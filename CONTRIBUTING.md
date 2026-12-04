# Contributing

Thank you for considering a contribution to the Python engine of ProcessGrid. This document explains how to propose a change, what every commit must carry, and how to check your work before review.

By taking part you agree to follow the [Code of Conduct](CODE_OF_CONDUCT.md). Report security problems as described in [SECURITY.md](SECURITY.md), not in a public issue.

## The engine follows the specification

This engine implements the ProcessGrid specification (`processgrid-spec`). What a manifest means and what an engine must do are defined there, by the specification text and its conformance suite, not by this code.

- A change in behaviour starts in the specification. Once the specification and its conformance suite define it, the engine follows.
- The engine is tested against one pinned release of the specification ([`conformance/spec-release.txt`](conformance/spec-release.txt)).
- If you find that the specification is wrong, unclear or impossible to implement, report it to the specification project, with the case that shows it. Do not work around it here: no special case for one conformance case, no behaviour that departs from the text, no hand edit of data taken from the specification.

## How to propose a change

1. **For a small change, open a pull request.** Describe what changes and why. If it fixes an issue, link the issue.
2. **For a larger change, open an issue first** and describe what you intend, so that the approach can be agreed before you write the code.
3. **Follow the rules of the repository** in [docs/conventions.md](docs/conventions.md): typing, tests, coverage, mutation testing, errors, dependencies and the purity of the core. The layers and the import rules are described in [docs/architecture.md](docs/architecture.md).
4. **Run the checks** and make sure they pass before you ask for review.

The maintainer reviews pull requests and decides whether they are merged. Expect questions and requests for changes; that is the normal course of a review, not a rejection.

## Running the checks

You need [uv](https://docs.astral.sh/uv/). From the repository root:

```sh
uv sync --locked
scripts/verify.sh            # every check, in order
scripts/verify.sh <check>    # one check, for example: scripts/verify.sh types
scripts/verify.sh --list     # the names of the checks
```

Each check ends with one verdict line, `<check>: PASS` or `<check>: FAIL`. The same checks run on every pull request, and a pull request is not merged while they fail. What each check gates is listed in the [README](README.md#checks).

If a check fails, fix the code. Do not weaken or remove a check, a test or a threshold to make the failure go away. If you think a check is wrong, propose the change to the check separately and explain why.

## Writing

- Prose uses British spelling.
- Markdown paragraphs are written on one line each, without hard wrapping.
- Relative links must resolve.

## Commit style

Commits follow [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/):

```text
type(scope): subject
```

- `type` is one of `feat`, `fix`, `docs`, `test`, `refactor`, `perf`, `build`, `ci`, `chore`, `style` or `revert`; `release/check.sh commits` checks it.
- `scope` is optional and names the part of the engine that changes, for example `cel`, `validator`, `interpreter` or `cli`.
- `subject` is in the imperative mood ("add", not "added" or "adds"), is not capitalised, has no full stop at the end, and the whole first line is 72 characters or fewer.
- A body is optional. Use it to explain why, not what.
- A breaking change of the public API is marked with `!` after the type or scope, or with a `BREAKING CHANGE:` footer.
- One logical change per commit.

```text
feat(cel): evaluate string concatenation
```

## Sign-off: the Developer Certificate of Origin

This project does not ask you to sign a contributor licence agreement. Instead, every commit must be signed off under the Developer Certificate of Origin (DCO), version 1.1. By signing off you certify that you have the right to submit the contribution under the project's licence, the Apache License 2.0.

Sign off by adding the `-s` flag when you commit:

```sh
git commit -s -m "fix(validator): report the location of a duplicate step"
```

Git then adds a line to the commit message, built from your `user.name` and `user.email`:

```text
Signed-off-by: Ada Example <ada@example.org>
```

Use a name and an email address by which you can be identified and reached. A pull request in which any commit lacks a sign-off is not merged. To add a missing sign-off to your last commit, run `git commit --amend -s --no-edit`; for several commits, run `git rebase --signoff <base>`.

The sign-off is a statement made by a person. If you use an AI coding agent, the sign-off is still yours: you certify the contribution, including the parts the agent wrote.

The full text of the certificate, as published at <https://developercertificate.org/>, is:

```text
Developer Certificate of Origin
Version 1.1

Copyright (C) 2004, 2006 The Linux Foundation and its contributors.

Everyone is permitted to copy and distribute verbatim copies of this
license document, but changing it is not allowed.


Developer's Certificate of Origin 1.1

By making a contribution to this project, I certify that:

(a) The contribution was created in whole or in part by me and I
    have the right to submit it under the open source license
    indicated in the file; or

(b) The contribution is based upon previous work that, to the best
    of my knowledge, is covered under an appropriate open source
    license and I have the right under that license to submit that
    work with modifications, whether created in whole or in part
    by me, under the same open source license (unless I am
    permitted to submit under a different license), as indicated
    in the file; or

(c) The contribution was provided directly to me by some other
    person who certified (a), (b) or (c) and I have not modified
    it.

(d) I understand and agree that this project and the contribution
    are public and that a record of the contribution (including all
    personal information I submit with it, including my sign-off) is
    maintained indefinitely and may be redistributed consistent with
    this project or the open source license(s) involved.
```
