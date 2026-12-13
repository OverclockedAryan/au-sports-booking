import { describe, expect, it } from 'vitest';
import type { Me, VerificationStatus } from '@/lib/api/types';
import { makeMe } from '@/test/utils';
import { homePathFor, STAGE_HOME, studentStage } from './stage';

describe('studentStage / homePathFor', () => {
  it.each<[VerificationStatus, boolean, string]>([
    ['APPROVED', true, '/book'],
    ['PENDING', true, '/pending'],
    ['REVOKED', true, '/rejected'],
    ['EXPIRED', true, '/reverify'],
    // Onboarding not finished wins over any status.
    ['PENDING', false, '/onboarding/details'],
    ['APPROVED', false, '/onboarding/details'],
  ])('%s, onboarding_complete=%s → %s', (status, complete, path) => {
    const me = makeMe({ verification_status: status, onboarding_complete: complete });
    expect(STAGE_HOME[studentStage(me)]).toBe(path);
    expect(homePathFor(me)).toBe(path);
  });

  it('treats an unknown status from a newer API as waiting, never as approved', () => {
    const me = makeMe({ verification_status: 'SUSPENDED' as unknown as VerificationStatus });
    expect(studentStage(me)).toBe('pending');
  });

  it('sends every staff role to /admin whatever their status, and nobody to /login', () => {
    for (const role of ['super_admin', 'reception_admin', 'view_only'] as const) {
      expect(homePathFor(makeMe({ role, onboarding_complete: false }))).toBe('/admin');
    }
    expect(homePathFor(null)).toBe('/login');
    expect(homePathFor(undefined)).toBe('/login');
  });

  it('never routes a student to a staff page', () => {
    const statuses: VerificationStatus[] = ['PENDING', 'APPROVED', 'REVOKED', 'EXPIRED'];
    for (const status of statuses) {
      for (const complete of [true, false]) {
        const me: Me = makeMe({ verification_status: status, onboarding_complete: complete });
        expect(homePathFor(me)).not.toMatch(/^\/admin/);
      }
    }
  });
});
