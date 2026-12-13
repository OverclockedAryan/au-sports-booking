import adminUsersSchemaPy from '../../../../backend/app/schemas/admin_users.py?raw';
import verificationPy from '../../../../backend/app/services/verification.py?raw';
import { describe, expect, it } from 'vitest';
import { addMonths } from '@/mocks/rules';
import {
  cleanReason,
  paramsFor,
  REJECT_REASONS,
  renewalLabel,
  searchTerm,
  studentName,
  visibleLength,
} from './verificationModel';

/**
 * The preview must be the sentence the server stores and emails. Until the API exposes the
 * defaults, the copy lives in both places and this test keeps them identical.
 */
function serverDefaults(): Record<string, string> {
  const block = verificationPy.slice(verificationPy.indexOf('DEFAULT_REJECTION_MESSAGES: Final'));
  const end = block.indexOf('\n)\n');
  const entries: Record<string, string> = {};
  for (const match of block
    .slice(0, end)
    .matchAll(/RejectionCode\.(\w+): \(?((?:\s*"[^"]*")+)\s*\)?,/g)) {
    entries[match[1]] = [...match[2].matchAll(/"([^"]*)"/g)].map((m) => m[1]).join('');
  }
  return entries;
}

describe('reject reasons', () => {
  it('offers the five codes with the same default messages as the server', () => {
    const defaults = serverDefaults();
    expect(Object.keys(defaults).sort()).toEqual([
      'NAME_MISMATCH',
      'NOT_AU_ID',
      'OTHER',
      'PHOTO_UNCLEAR',
      'PROGRAM_YEAR_MISMATCH',
    ]);
    expect(REJECT_REASONS.map((r) => r.code).sort()).toEqual(Object.keys(defaults).sort());
    for (const reason of REJECT_REASONS) {
      if (reason.code !== 'OTHER') expect(reason.message).toBe(defaults[reason.code]);
    }
  });
});

describe('paramsFor', () => {
  it('only sends a search the server accepts (2+ characters)', () => {
    expect(paramsFor('waiting', 'a')).toEqual({ status: 'PENDING', page: 1, page_size: 25 });
    expect(paramsFor('waiting', ' ri ', 2)).toEqual({
      status: 'PENDING',
      q: 'ri',
      page: 2,
      page_size: 25,
    });
    expect(paramsFor('expiring', '')).toMatchObject({
      status: 'APPROVED',
      expiring_within_days: 30,
    });
  });
});

describe('studentName', () => {
  it('falls back to the AU email when the name is missing or blank', () => {
    expect(studentName({ full_name: 'Riya Shah', email: 'riya@ahduni.edu.in' })).toBe('Riya Shah');
    expect(studentName({ full_name: null, email: 'kunal@ahduni.edu.in' })).toBe(
      'kunal@ahduni.edu.in',
    );
    expect(studentName({ full_name: '   ', email: 'kunal@ahduni.edu.in' })).toBe(
      'kunal@ahduni.edu.in',
    );
  });
});

describe('searchTerm', () => {
  it('sends 2+ characters after trimming, and never the LIKE wildcards on their own', () => {
    expect(searchTerm(' a ')).toBe('');
    expect(searchTerm(' %_ ')).toBe('%_'); // the server escapes LIKE wildcards; sent as typed
    expect(searchTerm('x'.repeat(150))).toHaveLength(150);
  });
});

describe('reject message: cleanReason and visibleLength (same rules as the API)', () => {
  it('does not count invisible characters', () => {
    expect(visibleLength('\u200b\u200c\u200d\u2060\u202e')).toBe(0);
    expect(visibleLength('\ufeff\u00ad\u180e\u2061\u2064')).toBe(0);
    expect(visibleLength('\u3164\u3164\u115f\u1160\uffa0\u2800\u034f')).toBe(0);
    expect(visibleLength('ab\u200b\u200b\u200bc')).toBe(3);
  });

  it('counts real text in any script, and an emoji once, as the server does', () => {
    expect(visibleLength('ફોટો\u200cખ')).toBe(5);
    expect(visibleLength('Retake 👍')).toBe(8);
    expect(visibleLength('a b c')).toBe(5);
  });

  it('treats every blank letter the API lists as invisible (backend BLANK_CHARACTERS)', () => {
    const listed = /BLANK_CHARACTERS = frozenset\("([^"]+)"\)/.exec(adminUsersSchemaPy)?.[1];
    const blanks = (listed ?? '').match(/\\u[0-9a-f]{4}/g) ?? [];
    expect(blanks.length).toBeGreaterThan(0);
    for (const escape of blanks) {
      expect(visibleLength(String.fromCharCode(parseInt(escape.slice(2), 16)))).toBe(0);
    }
  });

  it('removes direction controls and trims invisible ends, but keeps joiners inside text', () => {
    expect(cleanReason('Retake \u202ethe photo\u202c please')).toBe('Retake the photo please');
    expect(cleanReason('\u2066Retake\u2069 \u202a\u202b\u202d it\u2067\u2068.')).toBe('Retake  it.');
    expect(cleanReason('\u200b\ufeff Retake it. \u2060\u3164')).toBe('Retake it.');
    expect(cleanReason('blurry.\r\n\tRetake\u0000')).toBe('blurry. Retake');
    expect(cleanReason('क्\u200dष photo')).toBe('क्\u200dष photo');
    expect(cleanReason('Not an ID 👨\u200d👩\u200d👧')).toBe('Not an ID 👨\u200d👩\u200d👧');
  });
});

describe('renewalLabel (ADR-012: approval date + verification_validity_months)', () => {
  it('counts calendar months from today, also across a month-end clamp', () => {
    expect(renewalLabel('2027-06-13', '2026-12-13')).toBe('6 months from today');
    expect(renewalLabel('2027-02-28', '2026-08-31')).toBe('6 months from today');
    expect(renewalLabel('2027-01-13', '2026-12-13')).toBe('1 month from today');
    expect(renewalLabel('2027-12-13', '2026-12-13')).toBe('12 months from today');
  });

  it('stays general until the server date is known', () => {
    expect(renewalLabel('2027-06-13', undefined)).toBe('the usual renewal');
  });
});

describe('renewalLabel — calendar edges and bad dates', () => {
  it.each([
    // 29 Feb: a leap day plus 12 months clamps to 28 Feb; 31 Aug + 6 lands on 29 Feb in a leap year.
    ['2029-02-28', '2028-02-29', '12 months from today'],
    ['2028-02-29', '2027-08-31', '6 months from today'],
    ['2028-08-29', '2028-02-29', '6 months from today'],
    // 31-day months into 30-day ones, and across year ends.
    ['2027-04-30', '2026-10-31', '6 months from today'],
    ['2027-06-30', '2026-12-31', '6 months from today'],
    ['2027-01-31', '2026-07-31', '6 months from today'],
    ['2027-01-01', '2026-12-01', '1 month from today'],
    // The whole 1-60 range of verification_validity_months.
    ['2031-12-11', '2026-12-11', '60 months from today'],
  ])('%s from %s is "%s"', (until, today, label) => {
    expect(renewalLabel(until, today)).toBe(label);
  });

  it('never claims "N months from today" for a date that is not exactly that', () => {
    // Day of month off (a proposal computed before IST midnight, read after it).
    expect(renewalLabel('2027-06-13', '2026-12-14')).toBe('the usual renewal');
    expect(renewalLabel('2027-06-01', '2026-12-13')).toBe('the usual renewal');
    // 31 Aug + 5 months is 31 Jan, so 30 Jan is not "5 months from today".
    expect(renewalLabel('2027-01-30', '2026-08-31')).toBe('the usual renewal');
  });

  it('stays general for today, a past date, or a date out of all proportion', () => {
    expect(renewalLabel('2026-12-11', '2026-12-11')).toBe('the usual renewal');
    expect(renewalLabel('2026-06-11', '2026-12-11')).toBe('the usual renewal');
    expect(renewalLabel('9999-12-31', '2026-12-11')).toBe('the usual renewal');
  });

  it.each([[''], ['garbage'], ['2027-13-01'], ['2027-02-30'], ['2027-6-1'], ['2027-06-13T00:00']])(
    'does not write "NaN months" for a malformed date %j',
    (until) => {
      expect(renewalLabel(until, '2026-12-11')).toBe('the usual renewal');
      expect(renewalLabel('2027-06-11', until || undefined)).toBe('the usual renewal');
    },
  );
});

describe('addMonths (mock server, same rule as the API)', () => {
  it('clamps to the last day of a shorter month', () => {
    expect(addMonths('2026-08-31', 6)).toBe('2027-02-28');
    expect(addMonths('2027-08-31', 6)).toBe('2028-02-29');
    expect(addMonths('2026-12-13', 6)).toBe('2027-06-13');
    expect(addMonths('2026-01-31', 1)).toBe('2026-02-28');
  });
});
