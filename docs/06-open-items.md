# Open Items

Decisions still pending from the team or AU. Anything here is deliberately **not** hardcoded; development proceeds with placeholders where noted. Each item is tracked as a GitHub issue labelled `decision-needed`.

| # | Item | Needed for | Owner / status | Issue |
|---|---|---|---|---|
| 1 | **Bootstrap Super admin email(s)** for `SUPER_ADMIN_EMAILS`, and who owns the GCP project / OAuth client in AU's Google Workspace | First staff sign-in | Team to provide | [#33](https://github.com/falakshah18/au-sports-booking/issues/33) |
| 2 | **AU VM details:** public or campus-only, OS, Docker allowed, subdomain (e.g. `sports.ahduni.edu.in`), HTTPS via AU certificate or Let's Encrypt | Production deploy | AU IT | [#106](https://github.com/falakshah18/au-sports-booking/issues/106) |
| 7 | **Show co-players' first names** to students booked in the same slot, or only counts? (Wireframes and API: counts only.) | Privacy and the slots API | Team | [#60](https://github.com/falakshah18/au-sports-booking/issues/60) |
| 8 | **Web licences for Zarah and Bliss 2** (AU brand fonts). If not available, ship with the free stand-ins Playfair Display + Source Sans 3 (ADR-010). | Final typography | AU branding / team | [#95](https://github.com/falakshah18/au-sports-booking/issues/95) |
| 11 | **Confirm with AU's branding / communications office** that the vector logo extracted from the brand guidelines PDF may be used in the app | Launch | Team / AU | [#107](https://github.com/falakshah18/au-sports-booking/issues/107) |

## Resolved since the last version

- **Item 3 — Sender mailbox.** **Resolved 2026-12-12 (#82):** for now a team-controlled mailbox sends the app's emails; the request to AU IT / the sports office for an official sender account is skipped. Until then the sender is a temporary team Gmail account using an App password ([#145](https://github.com/falakshah18/au-sports-booking/issues/145)); the account, 2-Step Verification and the App password are created by the team, outside git. The AU mailbox is a later swap through the `SMTP_*` variables only, with no code change ([ADR-005](./05-decisions/ADR-005-email-outbox.md)). Issue [#82](https://github.com/falakshah18/au-sports-booking/issues/82).
- **Item 4 — Verification expiry values.** **Resolved 2026-12-12 (#46):** everyone — students, faculty and staff — renews every 6 months and accepts the terms again at each renewal; no programme durations or academic year end ([ADR-012](./05-decisions/ADR-012-six-month-renewal.md)). Issue [#46](https://github.com/falakshah18/au-sports-booking/issues/46).
- **Item 5 — Admission year from the AU ID number.** **Resolved 2026-12-12 (#47): obsolete** — the admission year is not read from the ID number and no longer drives expiry (ADR-012). Issue [#47](https://github.com/falakshah18/au-sports-booking/issues/47).
- **Item 6 — Real sports and courts list.** **Resolved 2026-12-12 (#61):** Suryaraj enters the real sports and courts himself (add new sport / add new court, editable later); no capacity — every venue is a whole court. Issue [#61](https://github.com/falakshah18/au-sports-booking/issues/61).
- **Item 9 — Reception admins blocking courts.** **Resolved 2026-12-12 (#72):** both Reception admins and Super admins may block courts ([ADR-009](./05-decisions/ADR-009-staff-roles.md), amended). Issue [#72](https://github.com/falakshah18/au-sports-booking/issues/72).
- **Item 10 — Who approves IDs by default.** **Resolved 2026-12-12 (#48):** Reception admins and Super admins both approve new IDs and renew old IDs (`id_approver_roles`). Issue [#48](https://github.com/falakshah18/au-sports-booking/issues/48).
- **Item 13 — Retention of ID photos and personal data.** **Resolved 2026-12-12 (#109):** all personal data is deleted 6 months after a student stops using the system ([ADR-011](./05-decisions/ADR-011-data-retention.md), amends ADR-006). Issue [#109](https://github.com/falakshah18/au-sports-booking/issues/109).
- **Court capacity / per-player schema** — resolved by [ADR-008](./05-decisions/ADR-008-shared-capacity-courts.md) (capacity per venue, one spot per student per slot). Only the real numbers remain (item 6).
- **Official AU logo files** — vectors extracted from the AU brand guidelines PDF ([ADR-010](./05-decisions/ADR-010-brand-assets-fonts-icons.md), `docs/02-design/assets/brand/`). Font licences (item 8) and branding-office confirmation (item 11) remain.
- **Admin roles** — three fixed roles from the intern's wireframes ([ADR-009](./05-decisions/ADR-009-staff-roles.md)).
- **Architecture diagrams** (was item 12) — the ER, sequence and class diagrams were redrawn from Mermaid sources (`docs/03-architecture/assets/*.mmd`, [#22](https://github.com/falakshah18/au-sports-booking/issues/22)) and now show programmes, verification expiry, the email outbox, shared-capacity courts (`spot_no`, partial unique indexes) and the three staff roles. How to re-export them: [system-architecture.md](./03-architecture/system-architecture.md#how-to-update-the-diagrams). Item numbers are unchanged.

## New open questions (added 2026-12-12)

These came out of applying the team decisions. Each has a **stated default** that the docs follow — it is a default, not a decision.

| # | Question | Default applied | Needed for | Owner / status |
|---|---|---|---|---|
| 14 | **Phone number at registration (D6d):** the team marked it "?" (unconfirmed). ADR-002 and scope.md say students do not type a phone number and there is no phone login. Do we collect one at all, and why? | **Not collected.** No phone field is added; docs mark it "unconfirmed". | Registration form, privacy notice | Team |
| 15 | **"Year of enrollment / graduation" (D6b):** which does the team want to keep? | Keep `admission_year`; add optional **expected graduation year** as informational only (#155). Neither drives expiry. | Registration form | Team |
| 16 | **What does "6 months after usage stopped" mean (D2)?** | 6 months after the student's access ended (status `EXPIRED` or `REVOKED` with no renewal). Applies to ID photos, name, email, profile fields and `email_outbox` rows (#151). | Deletion job, privacy notice (#103) | Team / AU legal |
| 17 | **Should `bookings` and `audit_logs` be anonymised instead of kept for the life of the system?** (The repo had no written retention period for them before this PR.) | Not deleted, not anonymised. | Privacy compliance | Team / AU legal |
| 18 | **Retire the shared-capacity schema (ADR-008)?** Every venue now uses capacity 1 / whole court. | Schema kept; decision tracked in #153. | Simplicity | Team |
| 19 | **Interim sender limits and spam:** a consumer mailbox sends far fewer emails a day than Workspace, and mail from a non-AU address may land in spam for `@ahduni.edu.in` recipients. | `EMAIL_DAILY_LIMIT` now defaults to `400` (#74); `python -m app.cli send-test-email <address>` checks delivery (#145); spam placement and the `SMTP_FROM` default are still open (#154). | Production email | Team |
