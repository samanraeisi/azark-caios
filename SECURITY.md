# Security Policy

## Supported versions

AZARK is actively developed. Security fixes are prioritized for the current default branch. Older releases may not receive security updates; users should upgrade to a maintained version where possible.

## Reporting a vulnerability

Please report suspected vulnerabilities privately through GitHub's private vulnerability reporting for this repository. Include the affected component, impact, reproduction conditions, and any suggested mitigation. Do not include real credentials, personal data, or sensitive production information in the report.

If private reporting is unavailable, contact the maintainers through a private channel before sharing technical details publicly. Allow maintainers reasonable time to investigate and coordinate a fix before public disclosure.

## Security expectations

AZARK is experimental software and is not certified for safety-critical or industrial use. Deployers are responsible for reviewing configuration, restricting network exposure, protecting credentials, and validating the system for their environment.

Authentication, authorization, approval checks, and policy enforcement must fail closed. Do not bypass these controls to make a workflow succeed. Never commit credentials, private keys, access tokens, or real user data.
