# Security policy

## Reporting a vulnerability

Use GitHub's private vulnerability reporting to [report a vulnerability](https://github.com/gambtho/localgauge/security/advisories/new). Do not open a public issue for a suspected vulnerability.

Include the affected commit or tag, reproduction steps, impact and relevant paths. Attach the minimum excerpt needed. Replace credentials and private data with placeholders. If that blocks reproduction or could still expose data, describe where the evidence occurs.

## Scope

Reports may cover escape from the [Bubblewrap sandbox](docs/getting-started.md), credential exposure, unintended absolute paths, or private prompt and result data leaking from code or generated files.

The [experimental macOS sandbox](docs/run-on-mac.md) is in scope too. Please report a task that reads your files, writes outside its folder, connects to another computer or to a server that was already running, or keeps running after it ends. It is weaker than Bubblewrap by design, so these known limits are not vulnerabilities: a task sees your user name, the computer's name and real paths; other local programs can connect to a server the task starts; the task can reach a program that starts listening on a high port later; and with Homebrew tools it can read everything Homebrew installed.

## Out of scope

Unsupported hardware, model quality, expected scores and general questions are not vulnerability reports. Use a regular issue.

## Response

The maintainer aims to acknowledge private reports within five business days and provide an initial status after review. Hard-to-reproduce issues may take longer. Keep the report private. The advisory records acceptance, decline, a fix or closure without a fix, and coordinates disclosure.
