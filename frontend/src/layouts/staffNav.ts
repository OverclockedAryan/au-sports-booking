import {
  Ban,
  CalendarClock,
  CircleHelp,
  Ellipsis,
  GraduationCap,
  History,
  House,
  IdCard,
  ListChecks,
  LandPlot,
  SlidersHorizontal,
  Users,
  type LucideIcon,
} from 'lucide-react';
import { can, type Permission, type PermissionSubject } from '@/auth/permissions';
import type { StaffRole } from '@/lib/api/types';

export type StaffNavId =
  | 'home'
  | 'today'
  | 'ids'
  | 'blocks'
  | 'history'
  | 'venues'
  | 'programs'
  | 'staff'
  | 'settings'
  | 'audit'
  | 'help'
  | 'more';

export interface StaffNavItem {
  id: StaffNavId;
  /** Sidebar / page label (brief §3 plain-language names). */
  label: string;
  /** Shorter label for mobile bottom tabs. */
  tabLabel: string;
  to: string;
  icon: LucideIcon;
  /** null = every staff role. */
  permission: Permission | null;
  /** Match the path exactly (Home). */
  end?: boolean;
}

export const STAFF_NAV: Record<StaffNavId, StaffNavItem> = {
  home: {
    id: 'home',
    label: 'Home',
    tabLabel: 'Home',
    to: '/admin',
    icon: House,
    permission: 'view_dashboard',
    end: true,
  },
  today: {
    id: 'today',
    label: 'Today',
    tabLabel: 'Today',
    to: '/admin/today',
    icon: CalendarClock,
    permission: 'view_bookings',
  },
  ids: {
    id: 'ids',
    label: 'ID checks',
    tabLabel: 'IDs',
    to: '/admin/verifications',
    icon: IdCard,
    permission: 'review_ids',
  },
  blocks: {
    id: 'blocks',
    label: 'Block courts',
    tabLabel: 'Block',
    to: '/admin/blocks',
    icon: Ban,
    permission: 'block_courts',
  },
  history: {
    id: 'history',
    label: 'History & export',
    tabLabel: 'History',
    to: '/admin/history',
    icon: History,
    permission: 'view_history',
  },
  venues: {
    id: 'venues',
    label: 'Courts & spots',
    tabLabel: 'Courts',
    to: '/admin/venues',
    icon: LandPlot,
    permission: 'manage_setup',
  },
  programs: {
    id: 'programs',
    label: 'Programmes',
    tabLabel: 'Programmes',
    to: '/admin/programs',
    icon: GraduationCap,
    permission: 'manage_setup',
  },
  staff: {
    id: 'staff',
    label: 'Staff & roles',
    tabLabel: 'Staff',
    to: '/admin/staff',
    icon: Users,
    permission: 'manage_staff',
  },
  settings: {
    id: 'settings',
    label: 'Booking rules',
    tabLabel: 'Rules',
    to: '/admin/settings',
    icon: SlidersHorizontal,
    permission: 'manage_setup',
  },
  audit: {
    id: 'audit',
    label: 'Activity log',
    tabLabel: 'Activity',
    to: '/admin/audit',
    icon: ListChecks,
    permission: 'view_audit_log',
  },
  help: {
    id: 'help',
    label: 'Help & how-to',
    tabLabel: 'Help',
    to: '/admin/help',
    icon: CircleHelp,
    permission: null,
  },
  more: {
    id: 'more',
    label: 'More',
    tabLabel: 'More',
    to: '/admin/more',
    icon: Ellipsis,
    permission: null,
  },
};

/** Sidebar top group. */
export const PRIMARY_NAV: readonly StaffNavId[] = ['home', 'today', 'ids', 'blocks'];
/** Sidebar "MORE" group (also the body of the mobile More page, plus Help & Sign out). */
export const MORE_NAV: readonly StaffNavId[] = [
  'history',
  'venues',
  'programs',
  'staff',
  'settings',
  'audit',
];

/** Mobile bottom tabs per role (permissions.md §6); items the user can't use are dropped. */
export const MOBILE_TABS: Record<StaffRole, readonly StaffNavId[]> = {
  super_admin: ['home', 'today', 'ids', 'blocks', 'more'],
  reception_admin: ['home', 'today', 'ids', 'blocks', 'more'],
  view_only: ['home', 'today', 'history', 'more'],
};

/** Items of `ids` the user may use — the rest are hidden, never shown disabled. */
export function visibleNavItems(
  user: PermissionSubject,
  ids: readonly StaffNavId[],
): StaffNavItem[] {
  return ids
    .map((id) => STAFF_NAV[id])
    .filter((item) => item.permission === null || can(user, item.permission));
}
