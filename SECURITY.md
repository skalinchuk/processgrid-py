# Security policy

## What counts as a security problem here

This repository contains the Python engine of ProcessGrid: the core that reads, validates and interprets manifests, the runtime that executes them, the adapters it reaches the outside world through, and the command line. A security problem in this repository is, for example:

- a manifest, document or input that makes the engine read data, reach a system or run code it was not granted, or that the specification forbids;
- a manifest or document that makes the engine crash, hang or exhaust memory merely by reading or validating it;
- a defect in validation that lets a manifest the specification rejects run anyway;
- a vulnerability in a dependency that the engine is affected by;
- a vulnerability in the build, release or checking tools of this repository, or in its workflows;
- a secret or personal data committed by mistake.

A problem in the specification itself, one that makes every conforming engine unsafe when it is implemented as written, is reported to the ProcessGrid specification (`processgrid-spec`) as its security policy describes, not here. If you are unsure which applies, report it here; it is passed on if needed.

## How to report

Do not open a public issue, pull request or discussion for a security problem.

Report it privately to: [security@processgrid.ai](mailto:security@processgrid.ai)

Please include:

- what the problem is and which modules or files are affected;
- the version or commit of the engine you found it in;
- how it can be reproduced or exploited, with the smallest manifest or input that shows it;
- whether and when you intend to disclose it.

## What happens next

The maintainer confirms that the report was received, assesses it and tells you the outcome. If the problem is confirmed, the maintainer prepares a correction and agrees with you when and how it is disclosed. You are credited for the report unless you prefer not to be.

## Supported versions

No version of the engine has been released yet. Until the first release, corrections are made on the main branch only. Once releases exist, this section will say which of them receive security corrections.
