import type { StaffRole } from '@/lib/api/types';

/** Top to bottom on the role picker (AD06). */
export const ROLE_ORDER: readonly StaffRole[] = ['super_admin', 'reception_admin', 'view_only'];

export interface RoleCopy {
  bestFor: string;
  can: string;
  cant?: string;
}

/** "Best for / Can / Can't" per role (AD06). Reception admin depends on `id_approver_roles`. */
export function roleCopy(role: StaffRole, receptionApprovesIds: boolean): RoleCopy {
  switch (role) {
    case 'super_admin':
      return {
        bestFor: 'the sports office manager',
        can: 'Everything, including booking rules, courts and staff.',
      };
    case 'reception_admin':
      return receptionApprovesIds
        ? {
            bestFor: 'front-desk and sports staff',
            can: "Approve IDs, see today's bookings, mark no-shows, cancel bookings and block courts.",
            cant: "Can't change booking rules, courts, programmes or staff.",
          }
        : {
            bestFor: 'front-desk and sports staff',
            can: "See today's bookings, mark no-shows, cancel bookings and block courts.",
            cant: "Can't approve IDs or change booking rules, courts, programmes or staff.",
          };
    case 'view_only':
      return {
        bestFor: 'coaches, wardens, finance',
        can: 'See bookings, courts and reports.',
        cant: "Can't change anything.",
      };
  }
}

/** What a new Super admin will be able to change (asked once more before granting). */
export const SUPER_ADMIN_POWERS =
  'booking rules, courts & spots, programmes, staff & roles (including other Super admins), and court blocks that cancel students’ bookings';

export type Access = 'can' | 'see' | 'no';

/** "What each role can do" (permissions.md matrix), in words. */
export function roleMatrix(
  receptionApprovesIds: boolean,
): Array<{ capability: string; access: Record<StaffRole, Access> }> {
  return [
    {
      capability: "See Home and today's numbers",
      access: { super_admin: 'can', reception_admin: 'see', view_only: 'see' },
    },
    {
      capability: 'Approve or reject student IDs',
      access: {
        super_admin: 'can',
        reception_admin: receptionApprovesIds ? 'can' : 'no',
        view_only: 'no',
      },
    },
    {
      capability: 'Mark no-shows, cancel bookings',
      access: { super_admin: 'can', reception_admin: 'can', view_only: 'see' },
    },
    {
      capability: 'Block courts',
      access: { super_admin: 'can', reception_admin: 'can', view_only: 'no' },
    },
    {
      capability: 'Change booking rules, courts, programmes and staff',
      access: { super_admin: 'can', reception_admin: 'no', view_only: 'no' },
    },
    {
      capability: 'See history and download the spreadsheet',
      access: { super_admin: 'can', reception_admin: 'can', view_only: 'can' },
    },
    {
      capability: 'See the activity log',
      access: { super_admin: 'can', reception_admin: 'no', view_only: 'no' },
    },
  ];
}
