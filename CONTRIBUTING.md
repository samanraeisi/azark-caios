# Contributing to AZARK

Thank you for helping improve AZARK. Contributions should be focused, documented, and consistent with the project's local-first design and security boundaries.

## Before opening a change

- Search existing issues and pull requests for related work.
- For substantial changes, open an issue or discussion first to align on scope.
- Keep changes focused and avoid including generated artifacts, private data, or unrelated formatting.
- Use clear English for new documentation, comments, and docstrings.

## Development practices

- Preserve fail-closed authentication, authorization, approval, and policy behavior across AZK-R01..R22.
- Do not add mocks or stubs to tests. Prefer real behavior and the existing integration fixtures.
- Add focused regression coverage for behavior changes and run the relevant existing checks.
- Do not weaken validation, skip security checks, or convert an error into a success-shaped fallback.
- Keep secrets in local environment configuration or a supported secret store; never commit them.

## Pull requests

Describe the problem, summarize the implementation, identify security or compatibility implications, and list the commands used to validate the change. Link related issues where applicable. Keep each pull request reviewable and update documentation when behavior or setup changes.

Maintainers may request revisions, additional evidence, or changes in scope before merging. Passing CI is necessary but does not by itself establish production readiness.

## Reporting problems

Use the issue templates for ordinary bugs and feature proposals. Report security vulnerabilities privately as described in [SECURITY.md](SECURITY.md), not in a public issue.
