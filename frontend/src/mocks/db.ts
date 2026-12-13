/**
 * In-memory mock database with a realistic seed for TODAY (IST, mock clock).
 * Rebuilt on every page load; mutations last until reload. Shapes mirror
 * docs/03-architecture/database.md plus the v2 brief (venue capacity, spot_no, staff roles).
 *
 * Page agents: read/write `db.*` from your handlers; add seed rows here if your screen needs them.
 */
import type {
  AuditEntry,
  BlockRecurrence,
  BookingStatus,
  Program,
  RejectionCode,
  Role,
  Settings,
  Sport,
  Venue,
  VerificationStatus,
  Weekday,
} from '@/lib/api/types';
import { VERIFICATION_EXPIRED } from '@/lib/cancellationReason';
import { addDays, addMinutes, istDateTime, istWeekday } from '@/lib/time';
import { mockToday } from './clock';

/* ───────────────────────────── Row types ───────────────────────────── */

export interface DbUser {
  id: string;
  email: string;
  /** Null for staff added by email who have not signed in yet. */
  full_name: string | null;
  role: Role;
  verification_status: VerificationStatus;
  onboarding_complete: boolean;
  program_id: number | null;
  admission_year: number | null;
  verified_until: string | null;
  /** Reason the student reads after a rejection (status REVOKED). */
  rejection_reason: string | null;
  /** `reason_code` of the rejection; seeded rejections without one read as OTHER. */
  rejection_code?: RejectionCode | null;
  rejected_at: string | null;
  rejected_by_name: string | null;
  id_card_uploaded_at: string | null;
  /**
   * Mock-only: the photos sent with `POST /me/onboarding` (already compressed by the client).
   * `GET /admin/users/{id}/id-card/{side}` can serve these; seeded users have none (use idCardSvg).
   */
  id_card_photos?: { front: Blob; back: Blob };
  /** When the student ticked the storage consent (database.md `id_card_consent_at`). */
  id_card_consent_at?: string | null;
  is_resubmission: boolean;
  approved_by_name: string | null;
  approved_at: string | null;
  created_at: string;
  /** NULL = never signed in (e.g. staff added by email). */
  last_sign_in_at: string | null;
}

export interface DbBooking {
  id: string;
  user_id: string;
  venue_id: number;
  sport_id: number;
  booking_date: string;
  start_time: string;
  end_time: string;
  status: BookingStatus;
  cancellation_reason: string | null;
  /** Internal 1..capacity, chosen by the server. */
  spot_no: number;
  created_at: string;
  no_show_at: string | null;
  no_show_by_name: string | null;
}

export interface DbBlock {
  id: string;
  venue_id: number;
  recurrence_group_id: string | null;
  /** Mock-only: how the series was created (the real table stores just recurrence_group_id). */
  recurrence: BlockRecurrence | null;
  block_date: string;
  start_time: string;
  end_time: string;
  reason: string;
  created_by_name: string;
  created_at: string;
}

export type DbSport = Omit<Sport, 'venues'>;

export interface MockDb {
  settings: Settings;
  programs: Program[];
  sports: DbSport[];
  venues: Venue[];
  users: DbUser[];
  bookings: DbBooking[];
  blocks: DbBlock[];
  audit: AuditEntry[];
}

/* ───────────────────────────── Helpers ───────────────────────────── */

let idCounter = 0;
/** Unique id for new rows (`newId('b')` → "b-1042"). */
export function newId(prefix: string): string {
  idCounter += 1;
  return `${prefix}-${1000 + idCounter}`;
}

/** Deterministic PRNG so the seed is the same on every load. */
function mulberry32(seed: number) {
  let a = seed;
  return () => {
    a |= 0;
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function emailFor(name: string): string {
  return `${name
    .toLowerCase()
    .replace(/[^a-z ]/g, '')
    .trim()
    .replace(/\s+/g, '.')}@ahduni.edu.in`;
}

function baseUser(partial: Partial<DbUser> & Pick<DbUser, 'id' | 'full_name' | 'role'>): DbUser {
  return {
    email: partial.full_name ? emailFor(partial.full_name) : '',
    verification_status: 'APPROVED',
    onboarding_complete: true,
    program_id: null,
    admission_year: null,
    verified_until: null,
    rejection_reason: null,
    rejected_at: null,
    rejected_by_name: null,
    id_card_uploaded_at: null,
    is_resubmission: false,
    approved_by_name: null,
    approved_at: null,
    created_at: '2026-07-20T10:00:00+05:30',
    last_sign_in_at: '2026-12-01T09:00:00+05:30',
    ...partial,
  };
}

/* ───────────────────────────── Seed ───────────────────────────── */

const SETTINGS_DEFAULTS: Settings = {
  opening_time: '08:00',
  closing_time: '20:00',
  slot_duration_mins: 60,
  block_granularity_mins: 15,
  max_block_series_days: 183,
  quota_scope: 'per_sport',
  default_daily_quota: 1,
  max_courts_per_day: null,
  walk_in_cutoff_mins: 15,
  enable_self_cancellation: true,
  self_cancel_cutoff_mins: 30,
  advance_booking_days: 0,
  verification_validity_months: null,
  academic_year_end_month: null,
  academic_year_end_day: null,
  expiry_reminder_days: 30,
  no_show_after_mins: 10,
  id_approver_roles: ['super_admin', 'reception_admin'],
  updated_by_name: 'Sonia Mehta',
  updated_at: '2026-12-01T11:30:00+05:30',
};

const PROGRAMS: Program[] = [
  { id: 1, name: 'BTech', duration_years: 4, is_active: true },
  { id: 2, name: 'BSc', duration_years: 4, is_active: true },
  { id: 3, name: 'BA', duration_years: 4, is_active: true },
  { id: 4, name: 'BBA', duration_years: 4, is_active: true },
  { id: 5, name: 'BCom', duration_years: 4, is_active: true },
  { id: 6, name: 'IMBA', duration_years: 5, is_active: true },
  { id: 7, name: 'IMBTech', duration_years: 5, is_active: true },
  { id: 8, name: 'Life Sciences', duration_years: 5, is_active: true },
];

const SPORTS: DbSport[] = [
  {
    id: 1,
    name: 'Badminton',
    is_active: true,
    daily_quota_override: null,
    slot_duration_override: null,
  },
  {
    id: 2,
    name: 'Table tennis',
    is_active: true,
    daily_quota_override: null,
    slot_duration_override: null,
  },
  {
    id: 3,
    name: 'Tennis',
    is_active: true,
    daily_quota_override: null,
    slot_duration_override: null,
  },
];

/**
 * Sample courts, not AU's: the real sports and courts are entered by a Super admin, each a whole
 * court (decision #61), and production starts with none (#152). The Badminton (4) and Table
 * tennis (2) shared courts are kept on purpose: they exercise the shared-spots screens that stay
 * in the schema until #153, and many page tests rely on them. Tennis shows a whole court, which is
 * what every real court looks like; a court added on Courts & spots is one too.
 */
const VENUES: Venue[] = [
  { id: 1, sport_id: 1, name: 'Court 1', capacity: 4, is_active: true },
  { id: 2, sport_id: 1, name: 'Court 2', capacity: 4, is_active: true },
  { id: 3, sport_id: 1, name: 'Court 3', capacity: 4, is_active: true },
  { id: 4, sport_id: 1, name: 'Court 4', capacity: 4, is_active: true },
  {
    id: 8,
    sport_id: 1,
    name: 'Court 5',
    capacity: 4,
    is_active: false,
    maintenance_note: 'Net repair',
  },
  { id: 5, sport_id: 2, name: 'Table 1', capacity: 2, is_active: true },
  { id: 6, sport_id: 2, name: 'Table 2', capacity: 2, is_active: true },
  { id: 7, sport_id: 3, name: 'Court 1', capacity: 1, is_active: true },
];

/**
 * Booked players per hourly slot today (index 0 = 8:00 … 11 = 19:00). With the default mock
 * clock (2:20 PM) slots 0–5 are over and 6–11 show open / last spot / full / closed.
 * null = covered by the "Practice" block (no bookings).
 */
const TODAY_PATTERN: Record<number, (number | null)[]> = {
  1: [2, 4, 3, 1, 0, 2, 3, 4, 1, 2, null, 3],
  2: [4, 4, 2, 0, 1, 3, 4, 2, 0, 3, null, 1],
  3: [1, 2, 0, 3, 4, 1, 2, 3, 4, 1, 2, 0],
  4: [0, 1, 4, 2, 3, 0, 1, 2, 3, 3, 4, 2],
  5: [1, 2, 0, 1, 2, 0, 1, 2, 1, 0, 2, 1],
  6: [2, 0, 1, 2, 1, 1, 2, 1, 0, 2, 0, 1],
  7: [1, 0, 1, 1, 0, 1, 1, 0, 0, 1, 0, 1],
};

const FIRST_NAMES = [
  'Arjun',
  'Priya',
  'Rahul',
  'Sneha',
  'Karan',
  'Aditya',
  'Nisha',
  'Siddharth',
  'Kavya',
  'Varun',
  'Tara',
  'Dev',
  'Ira',
  'Yash',
  'Zoya',
  'Manav',
  'Aisha',
  'Harsh',
  'Mihir',
  'Sana',
  'Jay',
  'Riddhi',
  'Om',
  'Krisha',
  'Parth',
  'Esha',
  'Nikhil',
  'Anika',
  'Rohan',
  'Maya',
];
const LAST_NAMES = ['Reddy', 'Nair', 'Verma', 'Kulkarni', 'Malhotra', 'Bhatt', 'Agarwal', 'Jain'];

const WAITING_STUDENTS: Array<{
  id: string;
  name: string;
  program: number;
  year: number;
  hoursAgo: number;
}> = [
  { id: 'u-aarav', name: 'Aarav Patel', program: 1, year: 2025, hoursAgo: 5 },
  { id: 'u-neha', name: 'Neha Sharma', program: 4, year: 2024, hoursAgo: 7 },
  { id: 'u-kabir', name: 'Kabir Mehta', program: 6, year: 2026, hoursAgo: 20 },
  { id: 'u-ishaan', name: 'Ishaan Rao', program: 2, year: 2023, hoursAgo: 22 },
  { id: 'u-diya', name: 'Diya Joshi', program: 3, year: 2025, hoursAgo: 26 },
  { id: 'u-meera', name: 'Meera Vora', program: 8, year: 2024, hoursAgo: 30 },
  { id: 'u-riya', name: 'Riya Shah', program: 5, year: 2026, hoursAgo: 49 },
];

function createSeed(): MockDb {
  const today = mockToday();
  const yesterday = addDays(today, -1);
  const at = (date: string, hhmm: string) => istDateTime(date, hhmm);

  /* Users ---------------------------------------------------------------- */
  const users: DbUser[] = [];

  // Staff
  users.push(
    baseUser({
      id: 'u-sonia',
      full_name: 'Sonia Mehta',
      role: 'super_admin',
      last_sign_in_at: at(today, '08:45'),
    }),
    baseUser({
      id: 'u-ravi',
      full_name: 'Ravi Kumar',
      role: 'reception_admin',
      last_sign_in_at: at(today, '07:58'),
    }),
    baseUser({
      id: 'u-pooja',
      full_name: 'Pooja Desai',
      role: 'reception_admin',
      last_sign_in_at: at(yesterday, '17:10'),
    }),
    baseUser({
      id: 'u-amit',
      full_name: 'Amit Trivedi',
      role: 'view_only',
      last_sign_in_at: at(addDays(today, -3), '12:00'),
    }),
    baseUser({
      id: 'u-kunal',
      full_name: null,
      email: 'kunal.shah@ahduni.edu.in',
      role: 'view_only',
      created_at: at(addDays(today, -2), '15:20'),
      last_sign_in_at: null,
    }),
  );

  // Personas
  users.push(
    baseUser({
      id: 'u-student-new',
      full_name: 'Tanvi Kapoor',
      role: 'student',
      verification_status: 'PENDING',
      onboarding_complete: false,
      created_at: at(today, '13:55'),
    }),
    baseUser({
      id: 'u-student-rejected',
      full_name: 'Rohan Gupta',
      role: 'student',
      verification_status: 'REVOKED',
      program_id: 7,
      admission_year: 2025,
      id_card_uploaded_at: at(addDays(today, -2), '19:30'),
      rejection_reason:
        'The photo is blurry or too dark to read. Retake it in good light with all 4 corners showing.',
      rejected_at: at(yesterday, '16:40'),
      rejected_by_name: 'Pooja Desai',
    }),
    baseUser({
      id: 'u-student-approved',
      full_name: 'Ananya Iyer',
      role: 'student',
      program_id: 1,
      admission_year: 2024,
      verified_until: '2027-05-31',
      id_card_uploaded_at: '2026-08-02T10:15:00+05:30',
      approved_by_name: 'Ravi Kumar',
      approved_at: '2026-08-02T15:00:00+05:30',
    }),
    baseUser({
      id: 'u-student-expired',
      full_name: 'Vikram Nair',
      role: 'student',
      verification_status: 'EXPIRED',
      program_id: 4,
      admission_year: 2022,
      verified_until: yesterday,
      id_card_uploaded_at: '2026-01-10T09:00:00+05:30',
      approved_by_name: 'Ravi Kumar',
      approved_at: '2026-01-10T12:00:00+05:30',
    }),
  );

  // 7 students waiting for an ID check (Aarav is also the "Student – waiting" persona)
  for (const w of WAITING_STUDENTS) {
    const submitted = addMinutes(at(today, '14:00'), -w.hoursAgo * 60).toISOString();
    users.push(
      baseUser({
        id: w.id,
        full_name: w.name,
        role: 'student',
        verification_status: 'PENDING',
        program_id: w.program,
        admission_year: w.year,
        id_card_uploaded_at: submitted,
        created_at: submitted,
        is_resubmission: w.id === 'u-ishaan',
      }),
    );
  }

  // Approved students whose access ends within 30 days (ID checks → "Expiring soon").
  for (const [id, name, program, year, days] of [
    ['u-expiring-1', 'Farhan Qureshi', 4, 2022, 9],
    ['u-expiring-2', 'Lavanya Pillai', 2, 2022, 23],
  ] as const) {
    users.push(
      baseUser({
        id,
        full_name: name,
        role: 'student',
        program_id: program,
        admission_year: year,
        verified_until: addDays(today, days),
        id_card_uploaded_at: '2026-06-20T11:00:00+05:30',
        approved_by_name: 'Ravi Kumar',
        approved_at: '2026-06-20T15:30:00+05:30',
      }),
    );
  }

  // Approved student pool who fill the courts
  const pool: DbUser[] = [];
  const rand = mulberry32(42);
  LAST_NAMES.forEach((last, li) => {
    FIRST_NAMES.forEach((first, fi) => {
      if ((fi + li) % 2 !== 0) return; // 120 unique names
      pool.push(
        baseUser({
          id: `u-p${pool.length + 1}`,
          full_name: `${first} ${last}`,
          role: 'student',
          program_id: 1 + Math.floor(rand() * PROGRAMS.length),
          admission_year: 2022 + Math.floor(rand() * 5),
          verified_until: '2027-05-31',
          approved_by_name: rand() > 0.5 ? 'Ravi Kumar' : 'Pooja Desai',
          approved_at: '2026-08-05T12:00:00+05:30',
        }),
      );
    });
  });
  users.push(...pool);

  /* Bookings ------------------------------------------------------------- */
  const bookings: DbBooking[] = [];
  const sportOf = (venueId: number) => VENUES.find((v) => v.id === venueId)!.sport_id;
  const sportCursor: Record<number, number> = { 1: 0, 2: 40, 3: 80 };

  function addBooking(
    b: Omit<DbBooking, 'id' | 'sport_id' | 'no_show_at' | 'no_show_by_name'> & Partial<DbBooking>,
  ) {
    bookings.push({
      id: newId('b'),
      sport_id: sportOf(b.venue_id),
      no_show_at: null,
      no_show_by_name: null,
      ...b,
    });
  }

  // Today
  for (const [venueKey, pattern] of Object.entries(TODAY_PATTERN)) {
    const venueId = Number(venueKey);
    const sportId = sportOf(venueId);
    pattern.forEach((count, index) => {
      if (!count) return;
      const start = at(today, `${String(8 + index).padStart(2, '0')}:00`);
      const end = at(today, `${String(9 + index).padStart(2, '0')}:00`);
      for (let spot = 1; spot <= count; spot += 1) {
        const student = pool[sportCursor[sportId] % pool.length];
        sportCursor[sportId] += 1;
        // A couple of earlier games today had a no-show.
        const noShow =
          (venueId === 1 && index === 5 && spot === 2) ||
          (venueId === 5 && index === 3 && spot === 1);
        addBooking({
          user_id: student.id,
          venue_id: venueId,
          booking_date: today,
          start_time: start,
          end_time: end,
          status: noShow ? 'NO_SHOW' : 'CONFIRMED',
          cancellation_reason: null,
          spot_no: spot,
          created_at: addMinutes(start, -90 - spot * 7).toISOString(),
          no_show_at: noShow ? addMinutes(start, 14).toISOString() : null,
          no_show_by_name: noShow ? 'Ravi Kumar' : null,
        });
      }
    });
  }
  // A self-cancelled spot today (does not count as booked).
  addBooking({
    user_id: pool[7].id,
    venue_id: 3,
    booking_date: today,
    start_time: at(today, '16:00'),
    end_time: at(today, '17:00'),
    status: 'CANCELLED_BY_USER',
    cancellation_reason: null,
    spot_no: 1,
    created_at: at(today, '09:30'),
  });

  // The approved persona: one spot today (Table tennis, Table 1, 5 PM) + some history.
  const ananya = 'u-student-approved';
  addBooking({
    user_id: ananya,
    venue_id: 5,
    booking_date: today,
    start_time: at(today, '17:00'),
    end_time: at(today, '18:00'),
    status: 'CONFIRMED',
    cancellation_reason: null,
    spot_no: 1,
    created_at: at(today, '10:05'),
  });
  addBooking({
    user_id: ananya,
    venue_id: 2,
    booking_date: addDays(today, -3),
    start_time: at(addDays(today, -3), '18:00'),
    end_time: at(addDays(today, -3), '19:00'),
    status: 'CONFIRMED',
    cancellation_reason: null,
    spot_no: 3,
    created_at: at(addDays(today, -3), '12:10'),
  });
  addBooking({
    user_id: ananya,
    venue_id: 7,
    booking_date: addDays(today, -5),
    start_time: at(addDays(today, -5), '08:00'),
    end_time: at(addDays(today, -5), '09:00'),
    status: 'CANCELLED_BY_USER',
    cancellation_reason: null,
    spot_no: 1,
    created_at: at(addDays(today, -5), '07:20'),
  });
  addBooking({
    user_id: ananya,
    venue_id: 1,
    booking_date: addDays(today, -8),
    start_time: at(addDays(today, -8), '18:00'),
    end_time: at(addDays(today, -8), '19:00'),
    status: 'CANCELLED_BY_ADMIN',
    cancellation_reason: 'Practice',
    spot_no: 2,
    created_at: at(addDays(today, -8), '11:00'),
  });
  // Yesterday's game cancelled by the office (S09 "Cancelled by office" card with the reason).
  addBooking({
    user_id: ananya,
    venue_id: 2,
    booking_date: yesterday,
    start_time: at(yesterday, '18:00'),
    end_time: at(yesterday, '19:00'),
    status: 'CANCELLED_BY_ADMIN',
    cancellation_reason: 'Court closed for inter-college practice. Sorry!',
    spot_no: 4,
    created_at: at(yesterday, '09:40'),
  });

  // The expired persona: tonight's booking was cancelled by the expiry sweep (no email that day).
  addBooking({
    user_id: 'u-student-expired',
    venue_id: 7,
    booking_date: today,
    start_time: at(today, '19:00'),
    end_time: at(today, '20:00'),
    status: 'CANCELLED_BY_ADMIN',
    cancellation_reason: VERIFICATION_EXPIRED,
    spot_no: 1,
    created_at: at(addDays(today, -2), '18:30'),
  });

  // Previous 7 days for History & export
  const histRand = mulberry32(7);
  for (let daysAgo = 1; daysAgo <= 7; daysAgo += 1) {
    const date = addDays(today, -daysAgo);
    for (const venue of VENUES.filter((v) => v.is_active)) {
      for (let hour = 8; hour < 20; hour += 1) {
        const count = Math.floor(histRand() * (venue.capacity + 1));
        for (let spot = 1; spot <= count; spot += 1) {
          const roll = histRand();
          const status: BookingStatus =
            roll < 0.8
              ? 'CONFIRMED'
              : roll < 0.88
                ? 'CANCELLED_BY_USER'
                : roll < 0.93
                  ? 'CANCELLED_BY_ADMIN'
                  : 'NO_SHOW';
          const student = pool[Math.floor(histRand() * pool.length)];
          const start = at(date, `${String(hour).padStart(2, '0')}:00`);
          addBooking({
            user_id: student.id,
            venue_id: venue.id,
            booking_date: date,
            start_time: start,
            end_time: at(date, `${String(hour + 1).padStart(2, '0')}:00`),
            status,
            cancellation_reason: status === 'CANCELLED_BY_ADMIN' ? 'Court maintenance' : null,
            spot_no: spot,
            created_at: addMinutes(start, -120).toISOString(),
            no_show_at: status === 'NO_SHOW' ? addMinutes(start, 15).toISOString() : null,
            no_show_by_name: status === 'NO_SHOW' ? 'Ravi Kumar' : null,
          });
        }
      }
    }
  }

  /* Blocks --------------------------------------------------------------- */
  const blocks: DbBlock[] = [];
  const todayWd = istWeekday(at(today, '12:00'));
  const practiceWeekdays = [
    ...new Set([todayWd, (todayWd + 2) % 7, (todayWd + 4) % 7]),
  ].sort() as Weekday[];
  const practiceRecurrence: BlockRecurrence = {
    weekdays: practiceWeekdays,
    from_date: addDays(today, -7),
    to_date: addDays(today, 90),
  };
  for (let offset = -7; offset <= 28; offset += 1) {
    const date = addDays(today, offset);
    if (!practiceWeekdays.includes(istWeekday(at(date, '12:00')) as Weekday)) continue;
    for (const venueId of [1, 2]) {
      blocks.push({
        id: newId('blk'),
        venue_id: venueId,
        recurrence_group_id: 'rg-practice',
        recurrence: practiceRecurrence,
        block_date: date,
        start_time: at(date, '18:00'),
        end_time: at(date, '19:00'),
        reason: 'Practice',
        created_by_name: 'Sonia Mehta',
        created_at: at(addDays(today, -10), '10:30'),
      });
    }
  }
  const tomorrow = addDays(today, 1);
  blocks.push({
    id: newId('blk'),
    venue_id: 7,
    recurrence_group_id: null,
    recurrence: null,
    block_date: tomorrow,
    start_time: at(tomorrow, '08:00'),
    end_time: at(tomorrow, '12:00'),
    reason: 'Inter-college tournament',
    created_by_name: 'Sonia Mehta',
    created_at: at(today, '09:00'),
  });
  // Blocks page: a block in 2 days that cancelled 3 students' spots ("3 students told by email").
  const inTwoDays = addDays(today, 2);
  blocks.push({
    id: newId('blk'),
    venue_id: 2,
    recurrence_group_id: null,
    recurrence: null,
    block_date: inTwoDays,
    start_time: at(inTwoDays, '16:00'),
    end_time: at(inTwoDays, '18:00'),
    reason: 'Inter-college practice',
    created_by_name: 'Sonia Mehta',
    created_at: at(today, '10:15'),
  });
  for (let spot = 1; spot <= 3; spot += 1) {
    addBooking({
      user_id: pool[20 + spot].id,
      venue_id: 2,
      booking_date: inTwoDays,
      start_time: at(inTwoDays, spot === 3 ? '17:00' : '16:00'),
      end_time: at(inTwoDays, spot === 3 ? '18:00' : '17:00'),
      status: 'CANCELLED_BY_ADMIN',
      cancellation_reason: 'Inter-college practice',
      spot_no: spot,
      created_at: at(today, '08:30'),
    });
  }

  /* Activity log ---------------------------------------------------------- */
  const audit: AuditEntry[] = [
    entry(
      'u-ravi',
      'Ravi Kumar',
      'reception_admin',
      'BOOKING_NO_SHOW',
      'booking',
      'b-noshow-1',
      'Badminton · Court 1, 1 PM',
      'Ravi Kumar marked a player as no-show on Badminton Court 1 (1 PM).',
      {},
      at(today, '13:14'),
    ),
    entry(
      'u-sonia',
      'Sonia Mehta',
      'super_admin',
      'BLOCK_CREATED',
      'block',
      'blk-tournament',
      'Tennis · Court 1',
      'Sonia Mehta closed Tennis Court 1 tomorrow 8 AM – 12 PM for "Inter-college tournament".',
      { after: { reason: 'Inter-college tournament' } },
      at(today, '09:00'),
    ),
    entry(
      'u-ravi',
      'Ravi Kumar',
      'reception_admin',
      'ID_APPROVED',
      'user',
      'u-p12',
      'Kavya Verma',
      "Ravi Kumar approved Kavya Verma's ID.",
      { after: { verification_status: 'APPROVED' } },
      at(today, '08:20'),
    ),
    entry(
      'u-pooja',
      'Pooja Desai',
      'reception_admin',
      'ID_REJECTED',
      'user',
      'u-student-rejected',
      'Rohan Gupta',
      "Pooja Desai rejected Rohan Gupta's ID photos: blurry or dark photo.",
      { reason: 'The photo is blurry or too dark to read.' },
      at(yesterday, '16:40'),
    ),
    entry(
      'u-pooja',
      'Pooja Desai',
      'reception_admin',
      'BOOKING_CANCELLED_BY_STAFF',
      'booking',
      'b-cancel-1',
      'Table tennis · Table 2, 5 PM',
      "Pooja Desai cancelled a player's booking on Table 2 (5 PM): Table needs repair.",
      { reason: 'Table needs repair' },
      at(yesterday, '15:05'),
    ),
    entry(
      'u-sonia',
      'Sonia Mehta',
      'super_admin',
      'STAFF_ADDED',
      'staff',
      'u-kunal',
      'kunal.shah@ahduni.edu.in',
      'Sonia Mehta added kunal.shah@ahduni.edu.in as View only.',
      { after: { role: 'view_only' } },
      at(addDays(today, -2), '15:20'),
    ),
    entry(
      'u-sonia',
      'Sonia Mehta',
      'super_admin',
      'VENUE_UPDATED',
      'venue',
      '4',
      'Badminton · Court 4',
      'Sonia Mehta changed Badminton Court 4 from 2 to 4 spots.',
      { before: { capacity: 2 }, after: { capacity: 4 } },
      at(addDays(today, -4), '11:45'),
    ),
    entry(
      'u-sonia',
      'Sonia Mehta',
      'super_admin',
      'VENUE_UPDATED',
      'venue',
      '8',
      'Badminton · Court 5',
      'Sonia Mehta closed Badminton Court 5 for new bookings.',
      { before: { is_active: true }, after: { is_active: false } },
      at(addDays(today, -6), '10:10'),
    ),
    entry(
      'u-sonia',
      'Sonia Mehta',
      'super_admin',
      'SETTINGS_UPDATED',
      'settings',
      '1',
      'Booking rules',
      'Sonia Mehta changed "No-show can be marked after" from 15 to 10 minutes.',
      { before: { no_show_after_mins: 15 }, after: { no_show_after_mins: 10 } },
      '2026-12-01T11:30:00+05:30',
    ),
    entry(
      'u-sonia',
      'Sonia Mehta',
      'super_admin',
      'BLOCK_CREATED',
      'block',
      'rg-practice',
      'Badminton · Courts 1–2',
      'Sonia Mehta closed Badminton Courts 1–2, 6–7 PM on repeat for "Practice".',
      { after: { reason: 'Practice', weekdays: practiceWeekdays } },
      at(addDays(today, -10), '10:30'),
    ),
    entry(
      'u-sonia',
      'Sonia Mehta',
      'super_admin',
      'STAFF_ADDED',
      'staff',
      'u-amit',
      'Amit Trivedi',
      'Sonia Mehta added amit.trivedi@ahduni.edu.in as View only.',
      { after: { role: 'view_only' } },
      '2026-09-01T10:00:00+05:30',
    ),
  ];

  return {
    settings: { ...SETTINGS_DEFAULTS },
    programs: PROGRAMS.map((p) => ({ ...p })),
    sports: SPORTS.map((s) => ({ ...s })),
    venues: VENUES.map((v) => ({ ...v })),
    users,
    bookings,
    blocks,
    audit,
  };
}

function entry(
  actorId: string,
  actorName: string,
  _actorRole: Role,
  action: string,
  targetType: string,
  targetId: string,
  _targetLabel: string,
  summary: string,
  details: AuditEntry['details'],
  createdAt: string,
): AuditEntry {
  return {
    id: newId('a'),
    actor_id: actorId,
    actor_name: actorName,
    action_type: action,
    target_type: targetType,
    target_id: targetId,
    summary,
    details,
    created_at: createdAt,
  };
}

export const db: MockDb = createSeed();

/** Rebuild the seed (used by tests). */
export function resetDb(): void {
  Object.assign(db, createSeed());
}

/** Append an Activity log row (every staff mutation must call this). */
export function logAudit(
  input: Omit<AuditEntry, 'id' | 'created_at'> & { created_at?: string },
): AuditEntry {
  const row: AuditEntry = {
    ...input,
    id: newId('a'),
    created_at: input.created_at ?? new Date().toISOString(),
  };
  db.audit.unshift(row);
  return row;
}

/**
 * Placeholder ID-card image (SVG) for `GET /admin/users/{id}/id-card/{side}`.
 * Draws the student's name/programme so staff screens have something realistic to compare.
 */
export function idCardSvg(user: DbUser, side: 'front' | 'back'): string {
  const program = PROGRAMS.find((p) => p.id === user.program_id)?.name ?? '-';
  const name = user.full_name ?? 'Unknown';
  const body =
    side === 'front'
      ? `<rect x="24" y="64" width="96" height="120" rx="6" fill="#E4E0DB"/>
         <text x="140" y="96" font-size="22" font-weight="700" fill="#1E2222">${name}</text>
         <text x="140" y="128" font-size="16" fill="#5F6566">${program} · Batch ${user.admission_year ?? '—'}</text>
         <text x="140" y="156" font-size="14" fill="#5F6566">Student</text>`
      : `<text x="24" y="96" font-size="16" fill="#5F6566">If found, please return to</text>
         <text x="24" y="122" font-size="16" fill="#5F6566">Ahmedabad University, Navrangpura</text>
         <rect x="24" y="150" width="300" height="34" fill="#1E2222"/>`;
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 240" width="400" height="240" font-family="sans-serif">
    <rect width="400" height="240" rx="14" fill="#F7F5F2" stroke="#CCC6BF"/>
    <rect width="400" height="44" rx="14" fill="#801214"/>
    <text x="24" y="29" font-size="16" font-weight="700" fill="#fff">AHMEDABAD UNIVERSITY · ${side.toUpperCase()}</text>
    ${body}
    <text x="24" y="222" font-size="11" fill="#939598">Mock ID card — not a real document</text>
  </svg>`;
}
