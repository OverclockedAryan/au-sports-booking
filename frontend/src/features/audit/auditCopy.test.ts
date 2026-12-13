import { describe, expect, it } from 'vitest';
import { actionLabel, changeLines, fieldLabel, valueWords } from './auditCopy';

describe('auditCopy', () => {
  it('turns action codes into words, tidying unknown ones', () => {
    expect(actionLabel('BLOCK_CREATED')).toBe('Block added');
    expect(actionLabel('STAFF_ROLE_CHANGED')).toBe('Role changed');
    expect(actionLabel('SOMETHING_NEW_HAPPENED')).toBe('Something new happened');
    expect(fieldLabel('capacity')).toBe('Players per time slot');
    expect(fieldLabel('some_new_field')).toBe('Some new field');
  });

  it('writes values in words, never raw codes or booleans', () => {
    expect(valueWords('capacity', 1)).toBe('Whole court');
    expect(valueWords('capacity', 4)).toBe('4 spots');
    expect(valueWords('is_active', false)).toBe('Closed');
    expect(valueWords('is_active', true)).toBe('Open');
    expect(valueWords('quota_scope', 'per_court')).toBe('per court');
    expect(valueWords('verification_status', 'REVOKED')).toBe('Rejected');
    expect(valueWords('verification_status', 'NEW_STATE')).toBe('NEW_STATE');
    expect(valueWords('weekdays', [0, 2, 4])).toBe('Mon, Wed, Fri');
    expect(valueWords('enable_self_cancellation', true)).toBe('On');
    expect(valueWords('self_cancel_cutoff_mins', 30)).toBe('30 min');
    expect(valueWords('advance_booking_days', 1)).toBe('1 day');
    expect(valueWords('expiry_reminder_days', 7)).toBe('7 days');
    expect(valueWords('verification_validity_months', 6)).toBe('6 months');
    // Programme length is gone (ADR-012): an old audit row that still carries a field this list
    // does not know reads as the tidied key and the plain number, never a crash.
    expect(fieldLabel('legacy_length_years')).toBe('Legacy length years');
    expect(valueWords('legacy_length_years', 4)).toBe('4');
    expect(valueWords('role', 'reception_admin')).toBe('Reception admin');
    expect(valueWords('id_approver_roles', ['super_admin', 'reception_admin'])).toBe(
      'Super admin and Reception admin',
    );
    expect(valueWords('name', '')).toBe('Not set');
    expect(valueWords('verified_until', null)).toBe('Not set');
    expect(valueWords('name', 'कोर्ट १ 🏸')).toBe('कोर्ट १ 🏸');
  });

  it('builds before → after lines, including added and removed keys', () => {
    expect(
      changeLines({
        before: { capacity: 2, maintenance_note: 'Net' },
        after: { capacity: 4, is_active: true },
      }),
    ).toEqual(['Players per time slot: 2 spots → 4 spots', 'Staff note was Net', 'Open: Open']);
    expect(changeLines({})).toEqual([]);
  });

  it('describes programme and renewal changes without any programme length (ADR-012)', () => {
    expect(actionLabel('PROGRAM_CREATED')).toBe('Programme added');
    expect(changeLines({ after: { name: 'BDes' } })).toEqual(['Name: BDes']);
    expect(changeLines({ before: { name: 'BCom' }, after: { name: 'Commerce' } })).toEqual([
      'Name: BCom → Commerce',
    ]);
    expect(
      changeLines({
        before: { verification_validity_months: 6 },
        after: { verification_validity_months: 1 },
      }),
    ).toEqual(['Approved access lasts: 6 months → 1 month']);
  });
});
