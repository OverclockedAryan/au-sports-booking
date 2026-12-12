import type { Me, Role, StaffRole } from '@/lib/api/types';

/**
 * Staff permission constants — docs/03-architecture/permissions.md §4, exactly. Uppercase names in
 * code (`Permission.BLOCK_COURTS`), lowercase wire values (`'block_courts'`) as sent by `GET /me`.
 *
 * | Permission        | Roles                                   |
 * |-------------------|-----------------------------------------|
 * | VIEW_DASHBOARD    | all staff                               |
 * | VIEW_BOOKINGS     | all staff                               |
 * | MANAGE_BOOKINGS   | super_admin, reception_admin            |
 * | REVIEW_IDS        | roles in id_approver_roles (SA always)  |
 * | DELETE_ID_PHOTOS  | super_admin                             |
 * | BLOCK_COURTS      | super_admin, reception_admin            |
 * | MANAGE_SETUP      | super_admin (rules, sports, courts & spots, programmes) |
 * | MANAGE_STAFF      | super_admin                             |
 * | VIEW_HISTORY      | all staff (incl. export)                |
 * | VIEW_AUDIT_LOG    | super_admin                             |
 *
 * Students have none. UI rule: hide (don't disable) what a role can't use — the API enforces.
 */
export const Permission = {
  VIEW_DASHBOARD: 'view_dashboard',
  VIEW_BOOKINGS: 'view_bookings',
  MANAGE_BOOKINGS: 'manage_bookings',
  REVIEW_IDS: 'review_ids',
  DELETE_ID_PHOTOS: 'delete_id_photos',
  BLOCK_COURTS: 'block_courts',
  MANAGE_SETUP: 'manage_setup',
  MANAGE_STAFF: 'manage_staff',
  VIEW_HISTORY: 'view_history',
  VIEW_AUDIT_LOG: 'view_audit_log',
} as const;

/** A permission's wire value, exactly as `GET /me` sends it in `permissions` ("block_courts"). */
export type Permission = (typeof Permission)[keyof typeof Permission];

export const PERMISSIONS: readonly Permission[] = Object.values(Permission);

/** Default `id_approver_roles` (database.md). */
export const DEFAULT_ID_APPROVER_ROLES: readonly StaffRole[] = ['super_admin', 'reception_admin'];

const ALL_STAFF: readonly Permission[] = [
  Permission.VIEW_DASHBOARD,
  Permission.VIEW_BOOKINGS,
  Permission.VIEW_HISTORY,
];

/** Role table (REVIEW_IDS is added from `id_approver_roles`, see `rolePermissions`). */
const ROLE_PERMISSIONS: Record<Role, readonly Permission[]> = {
  student: [],
  view_only: ALL_STAFF,
  reception_admin: [...ALL_STAFF, Permission.MANAGE_BOOKINGS, Permission.BLOCK_COURTS],
  super_admin: [
    ...ALL_STAFF,
    Permission.MANAGE_BOOKINGS,
    Permission.DELETE_ID_PHOTOS,
    Permission.BLOCK_COURTS,
    Permission.MANAGE_SETUP,
    Permission.MANAGE_STAFF,
    Permission.VIEW_AUDIT_LOG,
  ],
};

/**
 * Effective permissions for a role — mirrors the backend's `permissions_for()`.
 * `super_admin` always reviews IDs; `view_only` and students never do.
 */
export function rolePermissions(
  role: Role,
  idApproverRoles: readonly StaffRole[] = DEFAULT_ID_APPROVER_ROLES,
): ReadonlySet<Permission> {
  const perms = new Set<Permission>(ROLE_PERMISSIONS[role]);
  if (role === 'super_admin' || (role === 'reception_admin' && idApproverRoles.includes(role))) {
    perms.add(Permission.REVIEW_IDS);
  }
  return perms;
}

/** Keeps the known values of the server's `permissions` list (tolerates uppercase too). */
export function normalizePermissions(raw: readonly string[]): Permission[] {
  const known = new Set<string>(PERMISSIONS);
  return raw.map((p) => p.toLowerCase()).filter((p): p is Permission => known.has(p));
}

/** Who is being checked: a bare role, or a user (e.g. `Me`) that may carry server permissions. */
export type PermissionSubject =
  Role | (Pick<Me, 'role'> & { permissions?: readonly string[] | null }) | null | undefined;

export interface PermissionContext {
  /** Used only for the role-table fallback (when the subject has no `permissions` list). */
  idApproverRoles?: readonly StaffRole[];
}

/**
 * Can this user/role use `permission`?
 * 1. If the subject carries `permissions` from `GET /me`, that list wins (server-computed).
 * 2. Otherwise fall back to the role table (+ `id_approver_roles` for REVIEW_IDS).
 * So the mock backend and the real API behave the same.
 */
export function can(
  subject: PermissionSubject,
  permission: Permission,
  context: PermissionContext = {},
): boolean {
  if (!subject) return false;
  if (typeof subject === 'string') {
    return rolePermissions(subject, context.idApproverRoles).has(permission);
  }
  if (subject.role === 'student') return false;
  if (subject.permissions) return normalizePermissions(subject.permissions).includes(permission);
  return rolePermissions(subject.role, context.idApproverRoles).has(permission);
}
