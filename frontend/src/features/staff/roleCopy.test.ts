import { describe, expect, it } from 'vitest';
import { roleCopy, roleMatrix } from './roleCopy';

describe('roleCopy', () => {
  it('tells admins that Reception admins can block courts (with and without ID approval)', () => {
    const withIds = roleCopy('reception_admin', true);
    expect(withIds.can).toContain('block courts');
    expect(withIds.cant).not.toMatch(/block courts/i);

    const withoutIds = roleCopy('reception_admin', false);
    expect(withoutIds.can).toContain('block courts');
    expect(withoutIds.cant).toContain('approve IDs');
    expect(withoutIds.cant).not.toMatch(/block courts/i);
  });

  it('keeps Super admin unrestricted and View only read-only', () => {
    expect(roleCopy('super_admin', true).cant).toBeUndefined();
    expect(roleCopy('view_only', true).cant).toBe("Can't change anything.");
  });
});

describe('roleMatrix', () => {
  it.each([true, false])(
    'grants Block courts to Super admin and Reception admin (receptionApprovesIds=%s)',
    (receptionApprovesIds) => {
      const rows = roleMatrix(receptionApprovesIds);
      const blockRow = rows.find((row) => row.capability === 'Block courts');
      expect(blockRow).toEqual({
        capability: 'Block courts',
        access: { super_admin: 'can', reception_admin: 'can', view_only: 'no' },
      });

      const idRow = rows.find((row) => row.capability === 'Approve or reject student IDs');
      expect(idRow?.access).toEqual({
        super_admin: 'can',
        reception_admin: receptionApprovesIds ? 'can' : 'no',
        view_only: 'no',
      });
    },
  );
});
