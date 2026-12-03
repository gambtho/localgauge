# Security policy

## Reporting a vulnerability

Use GitHub's private vulnerability reporting to [report a vulnerability](https://github.com/gambtho/localgauge/security/advisories/new). Do not open a public issue for a suspected vulnerability.

Include the affected Git commit SHA or release tag, reproduction steps, potential impact, and relevant repository or result-file paths. Attach only the minimum excerpt needed for reproduction, replacing credentials and private data with placeholders. If redaction prevents reproduction or an excerpt could still expose private information, describe the evidence and where it occurs instead.

## Scope

Reports may cover escape from the [documented Bubblewrap sandbox](README.md#getting-started), credential exposure, unintended absolute filesystem paths in generated files, or private prompt and result data leaking from Localgauge code or generated files.

## Out of scope

Unsupported hardware requests, model quality differences, benchmark score expectations, and general questions are not vulnerability reports. Use a regular issue for those topics.

## Response

The maintainer aims to acknowledge every private report within five business days and provide an initial status after reviewing the evidence. Timing may be longer for issues that are difficult to reproduce. Keep the report private while it is reviewed. The maintainer will use the advisory to say when a report is accepted, declined, fixed, or closed without a fix, and to coordinate disclosure.
