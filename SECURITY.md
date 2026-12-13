# Security Policy

AU Sports Booking holds Ahmedabad University students' names, email addresses, bookings and ID card photos, so we take reports seriously and handle them privately.

## Reporting a Vulnerability

**Do not open a public issue, pull request or discussion for a security problem.** Report it privately through GitHub's private vulnerability reporting:

1. Open the repository's **Security** tab and choose **Report a vulnerability**
   (<https://github.com/falakshah18/au-sports-booking/security/advisories/new>).
2. Describe the problem, the affected part (endpoint, page, file or workflow), the steps to reproduce it and the impact you expect. A minimal proof of concept helps; a screenshot of someone else's data does not.

Only the maintainers can read the report. If you cannot use GitHub, ask a maintainer for a private contact without describing the problem in public.

## What to Expect

- **Acknowledgement** within 5 working days (IST).
- **First assessment** (whether we accept it, and how severe it is) within 10 working days.
- **Updates** at least every 2 weeks until it is fixed or closed, and a fix for confirmed high and critical issues as fast as we can ship one.
- **Disclosure:** we publish a GitHub security advisory once the fix is deployed, and credit you there unless you prefer otherwise. Please give us the chance to fix it before you talk about it publicly.

The maintainers are a small student team, so these are targets, not guarantees.

## Scope

In scope: the code and configuration in this repository and the service built from it.

- The API (`backend/`): sign-in, sessions and CSRF, role and permission checks, access to another student's data, booking rules that can be bypassed, ID photo upload and access, injection.
- The web app (`frontend/`): cross-site scripting, data shown to the wrong user.
- Deployment configuration (`deploy/`, `docker-compose*.yml`, the Dockerfiles) and the CI workflows (`.github/`).
- A secret committed to this repository, or a dependency vulnerability that is actually exploitable here.

Out of scope:

- Google accounts and AU's Google Workspace, AU's network and the VM itself (report those to AU IT).
- Denial-of-service or load testing, spam, and social engineering of sports-office staff.
- Reports from automated scanners without a demonstrated impact, and missing best-practice headers with no concrete attack.
- Vulnerabilities in third-party packages that are already public and that Dependabot tracks, unless you show they are exploitable in this application.

## Rules for Testing

- Test with your own accounts and data only. Never access, change or keep other people's data; if you reach any by accident, stop, do not keep a copy, and mention it in your report.
- Prefer a local copy (`docker compose up`, see the README) over the live service. Do not run automated scanners against the live service.

How we keep dependencies, images and the repository free of known vulnerabilities and leaked secrets: [docs/07-operations/security-scanning.md](docs/07-operations/security-scanning.md).
