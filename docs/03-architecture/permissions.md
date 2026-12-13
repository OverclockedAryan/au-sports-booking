# Role-Based Access Control (RBAC)

> Every user has exactly one `users.role`: `student`, `super_admin`, `reception_admin`, or `view_only`. The three staff roles and their permissions come from the intern's wireframe matrix and are kept exactly ([ADR-009](../05-decisions/ADR-009-staff-roles.md)). The API enforces every permission on every request; the UI only hides what a role can't use.

## 1. Roles
- **Student (`student`, `PENDING` / `REVOKED` / `EXPIRED`):** View the live slot grid (counts only), profile, their status page (`/pending`, `/rejected` or `/reverify`), and onboarding (`/onboarding/details`, `/onboarding/photos`: program, admission year, ID card upload/re-upload) only.
- **Student (`student`, `APPROVED`):** View the grid, book **one spot per slot** within `advance_booking_days`, `system_settings` quotas/cutoffs, and up to their `verified_until` date; invite friends by link; self-cancel when `enable_self_cancellation` is enabled (`now_ist < start_time` and `start_time - now_ist >= self_cancel_cutoff_mins`, or within the 3-minute `created_at` grace window while `now_ist < end_time`); and view personal booking history. Students only ever see counts for a slot, never other students' names.
- **Super admin (`super_admin`):** The sports office manager. Everything in the staff matrix below.
- **Reception admin (`reception_admin`):** Front desk / sports staff. Home, ID checks (while listed in `id_approver_roles`; new IDs and renewals), managing bookings, **blocking courts** (decided 2026-12-12, #72), and history & export.
- **View only (`view_only`):** Coaches, wardens, finance. Sees Home, Today (including rosters) and history, and can download exports; makes no changes.

Staff roles do **not** book courts, do **not** upload ID cards or need verification, and **never expire**. Staff accounts are stored with `verification_status = 'APPROVED'` and no `verified_until`.

## 2. Staff Permission Matrix

| Capability | Super admin | Reception admin | View only |
|---|---|---|---|
| See Home and today's numbers (dashboard, stats) | Can do | Can see | Can see |
| Approve / reject student IDs (incl. bulk approve, correcting programme/year, extending expiry) | Can do | Can do | No |
| Manage bookings (mark no-show, undo no-show, cancel a player's booking with reason) | Can do | Can do | Can see only |
| Block courts (create / edit / remove blocks, recurring) | Can do | Can do | No |
| Change booking rules, courts & spots, programmes, staff & roles | Can do | No | No |
| History & export (download spreadsheet) | Can do | Can do | Can do (view + download) |
| Activity log (audit log) | Can do | No | No |

How existing actions map onto the matrix:
- **ID row** also covers revoking a student and viewing ID card photos. "No" means View only users can't see the ID checks page or ID photos at all. Deleting a student's stored photos on request is permanent, so it is kept to Super admins (`DELETE_ID_PHOTOS` below).
- **Manage bookings row** also covers the optional staff manual booking on behalf of a student. "Can see only" means View only users can open Today and every roster, with no action buttons.
- **Booking rules row** covers all `system_settings` (including `id_approver_roles`), sports, courts and their `capacity` and open/closed status (closing a sport or court cancels its future bookings — [booking-engine.md §3](./booking-engine.md)), and programmes.

## 3. Who Approves IDs (`id_approver_roles`)
- A `system_settings` value (the intern's "Who approves first-time users"), listing the staff roles that hold the ID permission, for approving **new IDs and renewing old IDs**. Default (decided #48, 2026-12-12): `reception_admin` + `super_admin`.
- Only Super admins can change it (it is a booking rule). `super_admin` always stays in the list, so the matrix's "Can do" for Super admins always holds and ID checks can never be left without an approver; `view_only` and `student` can never be added. An invalid value is rejected with `400 INVALID_SETTINGS` by `validate_id_approver_roles()` (`app/services/settings_rules.py`, shared by every writer of the setting, starting with `PATCH /admin/settings`): the value must be a list of distinct roles, each `super_admin` or `reception_admin`, including `super_admin`; it is saved `super_admin` first, whatever order was sent. The database enforces the same rule with `ck_system_settings_id_approver_roles_valid` (one-dimensional, contains `super_admin`, only `super_admin` / `reception_admin`, each role once — tightened in migration 0013), so a direct `UPDATE` cannot store anything else either. Reading it is defensive as well: permission checks use `effective_id_approver_roles()` (`app/auth/permissions.py`), which always counts `super_admin`, counts `reception_admin` while it is listed, and ignores any other value instead of failing the request (`ck_system_settings_id_approver_roles_valid` already keeps such values out of the row). They never use `SystemSettings.approver_roles`, which raises on an unknown value.
- Removing `reception_admin` takes the ID permission (and the ID checks page) away from every Reception admin on their next request.
- It is the single switch for **every** ID check route: `GET /admin/users`, `GET /admin/users/{id}`, `POST /admin/users/bulk-approve`, `PATCH /admin/users/{id}/status`, `PATCH /admin/users/{id}/verification` and `GET /admin/users/{id}/id-card/{side}` all require `REVIEW_IDS` and nothing else. `DELETE /admin/users/{id}/id-card` is not an ID check: it requires `DELETE_ID_PHOTOS` (Super admin only) and does not depend on the setting. In the role-matrix table these six rows are marked "depends on `id_approver_roles`" ([testing-strategy.md](../04-engineering/testing-strategy.md)).

## 4. Server-Side Enforcement (FastAPI)
- **Read from the database on every request.** The existing `get_current_user` dependency loads the user (role and `verification_status`) from PostgreSQL on every request — never from the JWT ([auth.md](./auth.md)) — so role changes and removals take effect immediately. `id_approver_roles` is read from `system_settings` in the same way: the `get_settings` dependency (`app/api/deps.py`) loads the row on every request and never caches it.
- **Permission constants.** Endpoints declare *what* they need, not *which roles*; one map turns roles into permissions. This replaces the old single `require_admin` check.

| Permission | Roles | Covers (see [api-design.md](./api-design.md) for the full endpoint list) |
|---|---|---|
| `VIEW_DASHBOARD` | all staff | Home and today's numbers (`GET /admin/home`), analytics (`GET /admin/analytics`) |
| `VIEW_BOOKINGS` | all staff | Today board and per-slot rosters (`GET /admin/bookings/today`, `GET /admin/bookings/roster`) |
| `MANAGE_BOOKINGS` | `super_admin`, `reception_admin` | Mark no-show, undo no-show, cancel a player's booking with reason (`POST /admin/bookings/{id}/override` with `NO_SHOW`, `UNDO_NO_SHOW`, `CANCEL`), optional manual booking (`POST /admin/bookings/manual`) |
| `REVIEW_IDS` | roles in `id_approver_roles` | Approve, bulk approve, reject/revoke, correct programme/year, set or extend `verified_until`, view ID photos (`GET /admin/users`, `POST /admin/users/bulk-approve`, `PATCH /admin/users/{id}/status`, `PATCH /admin/users/{id}/verification`, `GET /admin/users/{id}/id-card/{side}`) |
| `DELETE_ID_PHOTOS` | `super_admin` | Delete a student's stored ID photos on request (`DELETE /admin/users/{id}/id-card`) |
| `BLOCK_COURTS` | `super_admin`, `reception_admin` | `/admin/blocks*` (list, preview, create, edit, delete, single or series) |
| `MANAGE_SETUP` | `super_admin` | `/admin/settings`, `/admin/sports*`, `/admin/venues*` (including `capacity`), `/admin/programs*` |
| `MANAGE_STAFF` | `super_admin` | `/admin/staff*` (list, add by email, change role, remove) |
| `VIEW_HISTORY` | all staff | `GET /admin/bookings/history` (JSON, CSV, `.xlsx`) |
| `VIEW_AUDIT_LOG` | `super_admin` | `GET /admin/audit-logs` |

Wire values: each constant's lowercase value (`view_dashboard`, `view_bookings`, `manage_bookings`, `review_ids`, `delete_id_photos`, `block_courts`, `manage_setup`, `manage_staff`, `view_history`, `view_audit_log`) is what `GET /me` sends in `permissions`. Effective matrix with the default `id_approver_roles` (`super_admin` + `reception_admin`):

| Permission | `student` | `super_admin` | `reception_admin` | `view_only` |
|---|---|---|---|---|
| `view_dashboard` | – | ✓ | ✓ | ✓ |
| `view_bookings` | – | ✓ | ✓ | ✓ |
| `manage_bookings` | – | ✓ | ✓ | – |
| `review_ids` | – | ✓ (always) | ✓ while in `id_approver_roles` | – |
| `delete_id_photos` | – | ✓ | – | – |
| `block_courts` | – | ✓ | ✓ | – |
| `manage_setup` | – | ✓ | – | – |
| `manage_staff` | – | ✓ | – | – |
| `view_history` | – | ✓ | ✓ | ✓ |
| `view_audit_log` | – | ✓ | – | – |

The same matrix as data — each role's fixed permissions, the default `id_approver_roles`, the effective permissions, and the frontend names — is [role-permissions.json](./role-permissions.json). A backend test (`tests/unit/test_role_permissions_json.py`) checks it against `ROLE_PERMISSIONS`, `permissions_for()` with the default settings row, and the `Permission` constant in `frontend/src/auth/permissions.ts`.

```python
# app/auth/permissions.py (abridged)
# Role and STAFF_ROLES come from app.models.enums (shared with the User model and the schemas;
# ck_users_role lists the same values) and are re-exported here, never redefined.
from app.models.enums import STAFF_ROLES, Role

class Permission(StrEnum):
    VIEW_DASHBOARD = "view_dashboard"
    ...                                   # the ten constants above
    VIEW_AUDIT_LOG = "view_audit_log"

ALL_STAFF = frozenset({Permission.VIEW_DASHBOARD, Permission.VIEW_BOOKINGS, Permission.VIEW_HISTORY})
ROLE_PERMISSIONS: Mapping[Role, frozenset[Permission]] = MappingProxyType({  # read-only
    Role.STUDENT: frozenset(),
    Role.VIEW_ONLY: ALL_STAFF,
    Role.RECEPTION_ADMIN: ALL_STAFF | {Permission.MANAGE_BOOKINGS, Permission.BLOCK_COURTS},
    Role.SUPER_ADMIN: ALL_STAFF | {
        Permission.MANAGE_BOOKINGS, Permission.DELETE_ID_PHOTOS, Permission.BLOCK_COURTS,
        Permission.MANAGE_SETUP, Permission.MANAGE_STAFF, Permission.VIEW_AUDIT_LOG,
    },
})  # REVIEW_IDS is in no role: it comes from id_approver_roles

def effective_id_approver_roles(settings: SystemSettings) -> frozenset[Role]:
    # Defensive read: super_admin always counts; reception_admin while listed; anything else
    # (unknown values, view_only, student) is ignored instead of failing the request.
    ...

def permissions_for(user: User, settings: SystemSettings) -> frozenset[Permission]:
    perms = set(ROLE_PERMISSIONS.get(user.role, frozenset()))
    if user.role in effective_id_approver_roles(settings):
        perms.add(Permission.REVIEW_IDS)
    return frozenset(perms)

class PermissionDependency:  # what require_permission(...) returns
    def __init__(self, permissions: frozenset[Permission]) -> None:
        self.__required_permissions__ = permissions  # marker read by the startup check and tests

    async def __call__(self, user: User = Depends(get_current_user),
                       settings: SystemSettings = Depends(get_settings)) -> User:
        if not user.is_staff:  # students are outside the staff matrix
            raise ApiError(403, ErrorCode.FORBIDDEN, "You don't have access to this.")
        if not self.__required_permissions__ <= permissions_for(user, settings):
            raise ApiError(403, ErrorCode.FORBIDDEN_ROLE, "You don't have permission to do this.")
        return user

def require_permission(*needed: Permission) -> PermissionDependency: ...  # staff holding ALL of them
def require_roles(*roles: Role) -> RoleDependency: ...  # role-only checks such as "students only";
# marker __required_roles__; a refused staff member gets FORBIDDEN_ROLE, anyone else FORBIDDEN

# Usage
@router.post("/admin/blocks", status_code=201)
async def create_block(
    body: BlockCreate,
    user: Annotated[User, Depends(require_permission(Permission.BLOCK_COURTS))],
): ...
```

- **Order of checks.** Not signed in → `401 UNAUTHENTICATED` (from `get_current_user`). FastAPI runs dependencies before it validates path, query and body parameters, so a refused caller with a well-formed request gets the `403`, not a `422`. Two exceptions: a body that is not valid JSON is rejected with `422` before any dependency runs, and dependencies declared before the permission dependency run (and can fail) first. So declare `require_permission(...)` in the route's or router's `dependencies=[...]` (those run first) or as the handler's first dependency.
- **Deny by default.** Every route that can answer a URL under `/api/v1/admin` must have a `require_permission(...)` dependency — as a parameter, in the route's or its router's `dependencies=[...]`, or anywhere in its dependency tree. `create_app()` (and the app's startup, for routes added later) raises `RuntimeError` naming every route without one, so such an app never starts. The check follows included routers, looks inside mounts, sub-apps and hosts that could reach the prefix (a mount whose routes cannot be listed, such as static files, always fails it), and also catches paths whose parameters or catch-alls can match it (`/api/v1/{section}/home`, `/api/v1/admin{rest:path}`). Plain Starlette routes and websocket routes there always fail it, and `require_roles(...)` alone does not count for `/admin` routes.
- **Student-only endpoints.** Booking, self-cancellation and onboarding (`POST /bookings`, `POST /bookings/{id}/cancel`, `POST /me/onboarding`) use `require_roles(Role.STUDENT)` plus, for booking, the existing verification check (`403 ACCOUNT_UNVERIFIED`), because staff never book courts or upload ID cards.
- **Denied requests** return `403 FORBIDDEN_ROLE` when a staff role lacks the permission, and `403 FORBIDDEN` when a student calls any `/admin/*` endpoint, whatever the UI shows ([error-handling.md](../04-engineering/error-handling.md)).
- **The UI asks, it doesn't guess.** `GET /me` returns the user's `role` and, for staff, their effective `permissions` (after applying `id_approver_roles`); the React app uses that list to decide what to show.
- **Frontend names.** `frontend/src/auth/permissions.ts` uses the same wire values, under the same upper-case names, for all ten permissions (including `DELETE_ID_PHOTOS` and `MANAGE_STAFF`). There is no separate export permission: viewing and downloading history both use `VIEW_HISTORY`. `can()` already prefers the `permissions` list from `GET /me` and falls back to the role table; what is left for #84 is a frontend test of that table against [role-permissions.json](./role-permissions.json).

  | Backend (`app/auth/permissions.py`) | Wire value | Frontend (`Permission.*` in `permissions.ts`) |
  |---|---|---|
  | `Permission.VIEW_DASHBOARD` | `view_dashboard` | `Permission.VIEW_DASHBOARD` |
  | `Permission.VIEW_BOOKINGS` | `view_bookings` | `Permission.VIEW_BOOKINGS` |
  | `Permission.MANAGE_BOOKINGS` | `manage_bookings` | `Permission.MANAGE_BOOKINGS` |
  | `Permission.REVIEW_IDS` | `review_ids` | `Permission.REVIEW_IDS` |
  | `Permission.DELETE_ID_PHOTOS` | `delete_id_photos` | `Permission.DELETE_ID_PHOTOS` |
  | `Permission.BLOCK_COURTS` | `block_courts` | `Permission.BLOCK_COURTS` |
  | `Permission.MANAGE_SETUP` | `manage_setup` | `Permission.MANAGE_SETUP` |
  | `Permission.MANAGE_STAFF` | `manage_staff` | `Permission.MANAGE_STAFF` |
  | `Permission.VIEW_HISTORY` | `view_history` | `Permission.VIEW_HISTORY` (viewing and export) |
  | `Permission.VIEW_AUDIT_LOG` | `view_audit_log` | `Permission.VIEW_AUDIT_LOG` |
- **Tests:** a permission-matrix test calls every `/admin/*` endpoint as each role and checks it gets success, `403 FORBIDDEN_ROLE` (staff) or `403 FORBIDDEN` (students) exactly as the matrix says. The table is `backend/tests/authz/role_matrix.py`, written by hand from this page and [api-design.md](./api-design.md); `backend/tests/authz/test_role_matrix.py` runs each row whose route is registered and lists the rest as skipped, and fails if a registered `/api/v1/admin` route has no row ([testing-strategy.md](../04-engineering/testing-strategy.md)).

## 5. Staff Accounts
- **Bootstrap:** On **initial user creation**, an email listed in the `SUPER_ADMIN_EMAILS` environment variable (renamed from `ADMIN_EMAILS`) is created as `super_admin`, skipping `/onboarding`. After that, the database role wins: later sign-ins never re-apply the environment variable, so role changes made on Staff & roles stick.
- **Pre-created by email:** When a Super admin adds a staff member on **Staff & roles** (`/admin/staff`, `POST /admin/staff`), a `users` row is created straight away with the lowercase `@ahduni.edu.in` email, the chosen role (View only if none is given) and `verification_status = 'APPROVED'` ([database.md](./database.md)). On that person's first Google sign-in they get the role — no onboarding, no ID upload, no expiry — and `full_name` is filled in from Google. If the email already belongs to a student account, that account switches to the staff role from its next request: the same `UPDATE` sets `verification_status = 'APPROVED'` and clears `verified_until` and `expiry_reminder_sent_at`, because `ck_users_staff_always_approved` requires staff rows to be approved with no expiry ([database.md](./database.md)).
- **Change role / remove:** Super admins can change any staff member's role or remove them. Removing a staff member takes the staff role away: the account goes back to `role = 'student'` with `verification_status = 'PENDING'` and `verified_until` cleared in one `UPDATE`, so the approved-student `CHECK` is never violated ([database.md](./database.md)); it would need ID verification before it could book, or an unused, unreferenced pre-created row is deleted. Addresses listed in `SUPER_ADMIN_EMAILS` always retain the pending student row to prevent bootstrap from restoring access. Staff access ends on the person's next request.
- **Last Super admin protection:** The API refuses (`409 LAST_SUPER_ADMIN`) any role change or removal that would leave no Super admin who has signed in at least once — including a Super admin demoting or removing themselves when they are the last one. The check runs inside the same transaction as the change and locks the Super admin rows (`SELECT ... FROM users WHERE role = 'super_admin' ORDER BY id FOR NO KEY UPDATE` — `users` rows are never locked `FOR UPDATE`; see [booking-engine.md §3](./booking-engine.md)), so two Super admins demoting each other at the same moment cannot leave the system with none.
- **Audit:** Every staff mutation — adding, re-roling, and removing staff, and every other change a staff member makes — writes an `audit_logs` row with the actor (`actor_id`), the action, the target, the time, and the before/after values in `details`.

## 6. UI Rule: Hide, Don't Disable
- Navigation items and actions a role can **never** use are **hidden**, not shown greyed out. (Hiding is only about tidiness and clarity — the API checks above are what actually protect each action.)
- Staff navigation visible per role (page routes from [pages.md](../02-design/pages.md)):

| Item | Route | Super admin | Reception admin | View only |
|---|---|---|---|---|
| Home | `/admin` | Yes | Yes | Yes |
| Today | `/admin/today` | Yes (with actions) | Yes (with actions) | Yes (no buttons) |
| ID checks | `/admin/verifications` | Yes | Yes, while in `id_approver_roles` | — |
| Block courts | `/admin/blocks` | Yes | Yes | — |
| More → History & export | `/admin/history` | Yes | Yes | Yes |
| More → Courts & spots, Programmes, Staff & roles, Booking rules, Activity log | `/admin/venues`, `/admin/programs`, `/admin/staff`, `/admin/settings`, `/admin/audit` | Yes | — | — |
| More → Help & how-to, Sign out | `/admin/help` | Yes | Yes | Yes |

- Opening a hidden page by URL shows "You don't have access to this page" with a link to Home, and the API refuses the request. Students who open any `/admin/*` URL are sent to `/book`.

- **Mobile bottom tabs:** Super admin — Home, Today, IDs, Block, More. Reception admin — Home, Today, IDs, Block, More (IDs hidden if Reception admins are removed from `id_approver_roles`). View only — Home, Today, History, More.
- **View only users** see a permanent gold "View only" tag in the header and one plain sentence: "You can view bookings and reports but can't make changes. Ask a Super admin if something needs fixing." No action buttons are rendered for them anywhere.
- **Home** shows the same task-first layout to every staff role, minus the cards and buttons the role can't use.
