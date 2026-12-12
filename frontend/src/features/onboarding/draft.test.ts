import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  admissionYears,
  clearOnboardingDraft,
  loadDetailsDraft,
  loadPhotoDraft,
  saveDetailsDraft,
  savePhotoDraft,
} from './draft';

const jpeg = (name: string) => new File([new Uint8Array(8)], name, { type: 'image/jpeg' });

beforeEach(() => {
  sessionStorage.clear();
  clearOnboardingDraft();
});
afterEach(() => vi.restoreAllMocks());

describe('details draft', () => {
  it('keeps only the programme id and year under onboarding-draft', () => {
    saveDetailsDraft({ program_id: 3, admission_year: 2023, email: 'x@ahduni.edu.in' } as never);
    expect(JSON.parse(sessionStorage.getItem('onboarding-draft')!)).toEqual({
      program_id: 3,
      admission_year: 2023,
    });
    expect(loadDetailsDraft()).toEqual({ program_id: 3, admission_year: 2023 });
  });

  it('is gone after clearOnboardingDraft', () => {
    saveDetailsDraft({ program_id: 3, admission_year: 2023 });
    savePhotoDraft('u-1', { front: jpeg('front.jpg') });
    clearOnboardingDraft();
    expect(sessionStorage.getItem('onboarding-draft')).toBeNull();
    expect(loadPhotoDraft('u-1')).toEqual({});
  });

  it('copes with storage that throws (private mode, quota)', () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('full', 'QuotaExceededError');
    });
    vi.spyOn(Storage.prototype, 'removeItem').mockImplementation(() => {
      throw new DOMException('denied', 'SecurityError');
    });
    expect(() => saveDetailsDraft({ program_id: 1, admission_year: 2024 })).not.toThrow();
    expect(() => clearOnboardingDraft()).not.toThrow();
  });
});

describe('admissionYears', () => {
  it('is this year back to ten years ago, newest first', () => {
    expect(admissionYears(2026)).toEqual([
      2026, 2025, 2024, 2023, 2022, 2021, 2020, 2019, 2018, 2017, 2016,
    ]);
  });
});

describe('photo draft', () => {
  it("never hands one student's ID photos to another (shared device, persona switch)", () => {
    savePhotoDraft('u-first', { front: jpeg('front.jpg') });
    expect(loadPhotoDraft('u-second')).toEqual({});
    expect(loadPhotoDraft('u-first').front?.name).toBe('front.jpg');
  });
});
