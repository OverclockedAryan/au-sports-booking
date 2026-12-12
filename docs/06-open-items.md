# Open Items

Decisions still pending from the team or AU. Anything here is deliberately **not** hardcoded; development proceeds with placeholders where noted. Each item is tracked as a GitHub issue labelled `decision-needed`.

| # | Item | Needed for | Owner / status | Issue |
|---|---|---|---|---|
| 1 | **Bootstrap Super admin email(s)** for `SUPER_ADMIN_EMAILS`, and who owns the GCP project / OAuth client in AU's Google Workspace | First staff sign-in | Team to provide | [#33](https://github.com/falakshah18/au-sports-booking/issues/33) |
| 2 | **AU VM details:** public or campus-only, OS, Docker allowed, subdomain (e.g. `sports.ahduni.edu.in`), HTTPS via AU certificate or Let's Encrypt | Production deploy | AU IT | [#106](https://github.com/falakshah18/au-sports-booking/issues/106) |
| 3 | **Sender mailbox** (e.g. `sports-noreply@ahduni.edu.in`) and method: Workspace app password or AU IT SMTP relay | Production email | AU IT | [#82](https://github.com/falakshah18/au-sports-booking/issues/82) |
| 4 | **Verification expiry values:** `verification_validity_months` (6 months proposed by Suryaraj), `academic_year_end` (day & month), and the **programme list with durations** (4 yrs most, 5 yrs IMBA / IMBTech / Life Sciences, …) | Automatic `verified_until`; until set, staff enter it manually | Team / sports dept | [#46](https://github.com/falakshah18/au-sports-booking/issues/46) |
| 5 | **Can admission year / course be derived from the AU ID or enrollment number format?** If yes, onboarding can pre-fill or validate it | Less manual checking | Falak to check | [#47](https://github.com/falakshah18/au-sports-booking/issues/47) |
| 6 | **Real list of sports & courts, capacity per court, and which venues are whole-court only** (placeholders seeded: Badminton ×3 at 4 players, Table Tennis ×2 at 2, Tennis ×1 whole court, Basketball, Football, Hockey whole court). The capacity *schema* is settled by ADR-008. | Production data (Super admins can also enter it in the UI) | Sports dept | [#61](https://github.com/falakshah18/au-sports-booking/issues/61) |
| 7 | **Show co-players' first names** to students booked in the same slot, or only counts? (Wireframes and API: counts only.) | Privacy and the slots API | Team | [#60](https://github.com/falakshah18/au-sports-booking/issues/60) |
| 8 | **Web licences for Zarah and Bliss 2** (AU brand fonts). If not available, ship with the free stand-ins Playfair Display + Source Sans 3 (ADR-010). | Final typography | AU branding / team | [#95](https://github.com/falakshah18/au-sports-booking/issues/95) |
| 9 | **Should Reception admins be allowed to block courts?** (Kept as the intern's matrix: no — Super admin only, ADR-009.) | Permissions | Team | [#72](https://github.com/falakshah18/au-sports-booking/issues/72) |
| 10 | **Default for who approves IDs** (`id_approver_roles`; default Reception admin + Super admin, Super admin always included) | Permissions | Team | [#48](https://github.com/falakshah18/au-sports-booking/issues/48) |
| 11 | **Confirm with AU's branding / communications office** that the vector logo extracted from the brand guidelines PDF may be used in the app | Launch | Team / AU | [#107](https://github.com/falakshah18/au-sports-booking/issues/107) |
| 13 | **How long to keep ID photos and other personal data after a student's access ends?** ADR-006 retains photos until a Super admin deletes them on the student's request (no time limit); the DPDP Act expects erasure once the purpose is served. Needs a retention period or a documented justification. | Privacy compliance before launch | Team / AU legal | [#109](https://github.com/falakshah18/au-sports-booking/issues/109) |

## Resolved since the last version

- **Court capacity / per-player schema** — resolved by [ADR-008](./05-decisions/ADR-008-shared-capacity-courts.md) (capacity per venue, one spot per student per slot). Only the real numbers remain (item 6).
- **Official AU logo files** — vectors extracted from the AU brand guidelines PDF ([ADR-010](./05-decisions/ADR-010-brand-assets-fonts-icons.md), `docs/02-design/assets/brand/`). Font licences (item 8) and branding-office confirmation (item 11) remain.
- **Admin roles** — three fixed roles from the intern's wireframes ([ADR-009](./05-decisions/ADR-009-staff-roles.md)).
- **Architecture diagrams** (was item 12) — the ER, sequence and class diagrams were redrawn from Mermaid sources (`docs/03-architecture/assets/*.mmd`, [#22](https://github.com/falakshah18/au-sports-booking/issues/22)) and now show programmes, verification expiry, the email outbox, shared-capacity courts (`spot_no`, partial unique indexes) and the three staff roles. How to re-export them: [system-architecture.md](./03-architecture/system-architecture.md#how-to-update-the-diagrams). Item numbers above are unchanged.
