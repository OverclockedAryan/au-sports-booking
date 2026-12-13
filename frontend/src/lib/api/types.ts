/**
 * API DTOs for the FastAPI backend (`/api/v1`).
 *
 * Contract: docs/03-architecture/api-design.md (+ database.md, error-handling.md, permissions.md).
 * Field names match the docs exactly. Where the docs are silent the choice is marked
 * `// TODO(contract): not in api-design.md` so the backend and frontend can settle it.
 * Conventions: snake_case fields, ISO 8601 timestamps with offset, dates `YYYY-MM-DD`,
 * wall-clock times `HH:MM` (IST).
 */

/* ───────────────────────────── Shared primitives ───────────────────────────── */

/** ISO 8601 timestamp with offset, e.g. `2026-12-11T14:00:00+05:30`. */
export type IsoDateTime = string;
/** Calendar date `YYYY-MM-DD` (IST). */
export type IsoDate = string;
/** Wall-clock time `HH:MM` (IST). */
export type HhMm = string;
/** 0 = Monday … 6 = Sunday (`weekdays: [0-6]`, Python `date.weekday()` convention). */
export type Weekday = 0 | 1 | 2 | 3 | 4 | 5 | 6;

/** Paginated list: `items`, `total`, `page`, `page_size` (history, audit logs). */
export interface Page<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
}

/* ───────────────────────────── Users, roles & auth ───────────────────────────── */

export type StaffRole = 'super_admin' | 'reception_admin' | 'view_only';
export type Role = 'student' | StaffRole;

export const STAFF_ROLES: readonly StaffRole[] = ['super_admin', 'reception_admin', 'view_only'];

export function isStaffRole(role: Role | null | undefined): role is StaffRole {
  return role === 'super_admin' || role === 'reception_admin' || role === 'view_only';
}

/** Staff rows are always `APPROVED` with `verified_until = null` (staff never expire). */
export type VerificationStatus = 'PENDING' | 'APPROVED' | 'REVOKED' | 'EXPIRED';

/**
 * `GET /programs` returns `id`, `name`; `/admin/programs` adds `is_active`. Programmes are only a
 * list of names: expiry never depends on programme length (ADR-012).
 */
export interface Program {
  id: number;
  name: string;
  is_active?: boolean;
}

/**
 * `settings` embedded in `GET /me` — exactly the api-design.md list. `max_block_series_days` is
 * added by #174 (Block courts for Reception admins, who can't read `GET /admin/settings`); it is
 * optional until that lands, and the block form falls back to the documented default.
 * `verification_validity_months` (#148, ADR-012) is for the student "renews every N months" copy;
 * read it through `renewalMonths()` / `renewalEvery()`, which fall back to 6.
 */
export type PublicSettings = Partial<Pick<Settings, 'max_block_series_days'>> &
  Pick<
    Settings,
    | 'opening_time'
    | 'closing_time'
    | 'slot_duration_mins'
    | 'block_granularity_mins'
    | 'quota_scope'
    | 'max_courts_per_day'
    | 'enable_self_cancellation'
    | 'self_cancel_cutoff_mins'
    | 'advance_booking_days'
    | 'no_show_after_mins'
    | 'default_daily_quota'
    | 'walk_in_cutoff_mins'
    | 'verification_validity_months'
  >;

/** `GET /me` — the signed-in user. */
export interface Me {
  id: string;
  email: string;
  /** The API sends `null` only for staff who have not signed in yet; a signed-in user always has a name. */
  full_name: string;
  role: Role;
  verification_status: VerificationStatus;
  verified_until: IsoDate | null;
  program: Program | null;
  admission_year: number | null;
  onboarding_complete: boolean;
  settings: PublicSettings;
  /**
   * Effective permissions computed by the server from the role matrix and `id_approver_roles`,
   * as sorted lowercase values ("view_dashboard", "block_courts", …) — see `Permission` in
   * auth/permissions.ts. Students get `[]`. Read through `can()` / `useCan()`.
   */
  permissions: string[];
  /** When both ID photos were last sent (ISO 8601, IST; S04 "Sent"); null until then and for staff. */
  id_card_uploaded_at: IsoDateTime | null;
  /** Set only while REVOKED (S11); plain text, never HTML; no staff name. Null otherwise. */
  rejection: MeRejection | null;
  /**
   * Re-verify page (S13). TODO(contract): added to `GET /me` by #43; not on `main` yet, so both
   * may be absent. Until then the page falls back to `verified_until` and hides the cancelled count.
   */
  expired_on?: IsoDate | null;
  cancelled_after_expiry_count?: number | null;
}

export interface MeRejection {
  reason_code: 'PHOTO_UNCLEAR' | 'NOT_AU_ID' | 'NAME_MISMATCH' | 'PROGRAM_YEAR_MISMATCH' | 'OTHER';
  message: string;
  rejected_at: IsoDateTime | null;
}

/** Why an ID was rejected (`reason_code`); the server stores a default message per code. */
export type RejectionCode = MeRejection['reason_code'];

/** A staff member named on a student: who approved (`approved_by`) or rejected. */
export interface StaffRef {
  id: string;
  /** Null for staff added by email who have not signed in yet. */
  full_name: string | null;
}

/** The `/me` rejection plus who rejected (staff may see it; students never do). */
export interface StudentRejection extends MeRejection {
  rejected_by: StaffRef | null;
}

/**
 * Which rule produced `proposed_verified_until`: always `validity_months` = approval date +
 * `verification_validity_months` (ADR-012: everyone renews every 6 months).
 */
export type ProposedUntilSource = 'validity_months';

/**
 * One student on the ID checks pages: an item of `GET /admin/users`, `GET /admin/users/{id}`,
 * and what approve / reject / correct return (api-design.md "ID Checks", `AdminStudent`).
 */
export interface AdminStudent {
  id: string;
  email: string;
  full_name: string | null;
  program: Program | null;
  admission_year: number | null;
  /** Effective status: an approval past `verified_until` reads `EXPIRED`. */
  verification_status: VerificationStatus;
  verified_until: IsoDate | null;
  /** When both ID photos were sent (IST); null until then. */
  id_card_uploaded_at: IsoDateTime | null;
  has_front_photo: boolean;
  has_back_photo: boolean;
  /** `GET /admin/users/{id}/id-card/{side}` (with the `/api/v1` prefix); null when missing. */
  front_photo_url: string | null;
  back_photo_url: string | null;
  approved_at: IsoDateTime | null;
  approved_by: StaffRef | null;
  /** Set only while `REVOKED`. */
  rejection: StudentRejection | null;
  /** The end date approving now would store: today + `verification_validity_months` (ADR-012). */
  proposed_verified_until: IsoDate;
  proposed_verified_until_source: ProposedUntilSource;
}

/**
 * `GET /admin/users` — a page of students plus the waiting-queue header. `waiting_count` and
 * `oldest_waiting_since` always describe the `PENDING` queue, whatever the filter.
 */
export interface AdminStudentList extends Page<AdminStudent> {
  waiting_count: number;
  /** IST; null when nobody waits. */
  oldest_waiting_since: IsoDateTime | null;
}

export type IdCardSide = 'front' | 'back';

/** `POST /me/onboarding` multipart fields. */
export interface OnboardingInput {
  program_id: number;
  admission_year: number;
  consent: true;
  front_image: Blob;
  back_image: Blob;
}

/**
 * `PATCH /admin/users/{id}/status` — approve. `expected_status` makes a stale click a
 * `409 INVALID_STATUS_TRANSITION` (the queue always sends 'PENDING').
 */
export interface ApproveUserInput {
  status: 'APPROVED';
  /** Leave out to store `proposed_verified_until` (approval date + 6 months, ADR-012). */
  verified_until?: IsoDate | null;
  /** The status the approver saw; a stale click is `409 INVALID_STATUS_TRANSITION`. */
  expected_status?: VerificationStatus | null;
  /** `id_card_uploaded_at` of the photos the approver looked at; new photos since are
   *  `409 ID_PHOTOS_CHANGED`. The ID checks page always sends it. */
  expected_id_card_uploaded_at?: IsoDateTime | null;
}

/**
 * … or reject a waiting student's ID (#40) / stop access. `reason` is the exact text the student
 * reads (5-300 characters); it may be left out for any `reason_code` except OTHER.
 */
export interface RejectUserInput {
  status: 'REVOKED';
  reason_code?: RejectionCode | null;
  reason?: string | null;
  expected_status?: VerificationStatus | null;
}

export type UpdateUserStatusInput = ApproveUserInput | RejectUserInput;

/**
 * `POST /admin/users/bulk-approve` (#41): 1-100 students, each once. `verified_until: null` gives
 * each approved student approval date + 6 months (ADR-012); a date is used for all of them.
 */
export interface BulkApproveInput {
  /** Each student with the `id_card_uploaded_at` of the photos the approver looked at (required). */
  students: { user_id: string; expected_id_card_uploaded_at: IsoDateTime }[];
  verified_until: IsoDate | null;
}

/**
 * Why a student in a bulk approval was left out (#41). Only that student is skipped. `NOT_PENDING`
 * also covers `REVOKED` / `EXPIRED` students, who are approved one at a time.
 */
export type BulkSkipReason = 'NOT_FOUND' | 'NOT_PENDING' | 'INCOMPLETE' | 'PHOTOS_CHANGED';

/** Where an approved student's `verified_until` came from: the 6-month rule or the picked date. */
export type VerifiedUntilSource = 'validity_months' | 'manual';

/** One student the bulk approval approved, with the date they can book until. */
export interface BulkApprovedStudent {
  id: string;
  full_name: string | null;
  verified_until: IsoDate;
  source: VerifiedUntilSource;
}

/**
 * `POST /admin/users/bulk-approve` response (`200` even when some are skipped). Every requested
 * id is in exactly one of `approved` and `skipped`, in request order (ADR-012: nobody waits for
 * a date, so there is no `needs_verified_until`).
 */
export interface BulkApproveResult {
  approved: BulkApprovedStudent[];
  skipped: { id: string; reason: BulkSkipReason }[];
  /** The length of `approved`. */
  approved_count: number;
}

/** `PATCH /admin/users/{id}/verification` */
export interface UpdateVerificationInput {
  program_id?: number;
  admission_year?: number;
  verified_until?: IsoDate | null;
}

/** `status` of `GET /admin/users`; `ALL` also lists students still on `/onboarding`. */
export type StudentListStatus = VerificationStatus | 'ALL';

/** `GET /admin/users?status=&expiring_within_days=&q=&page=&page_size=` */
export interface UserListParams {
  /** Defaults to `PENDING` (the waiting queue). */
  status?: StudentListStatus;
  /** 1-365; only valid with `APPROVED` (else `422`). */
  expiring_within_days?: number;
  /** 2-100 characters after trimming (else `422`). */
  q?: string;
  page?: number;
  /** At most 100; defaults to 25. */
  page_size?: number;
}

/* ───────────────────────────── Settings ───────────────────────────── */

export type QuotaScope = 'per_sport' | 'per_court';

/** `system_settings` (database.md). */
export interface Settings {
  opening_time: HhMm;
  closing_time: HhMm;
  slot_duration_mins: number;
  block_granularity_mins: number;
  max_block_series_days: number;
  quota_scope: QuotaScope;
  default_daily_quota: number;
  max_courts_per_day: number | null;
  walk_in_cutoff_mins: number;
  enable_self_cancellation: boolean;
  self_cancel_cutoff_mins: number;
  advance_booking_days: number;
  /** Staff can mark a no-show only this many minutes after the slot starts (>= 0). */
  no_show_after_mins: number;
  /** Staff roles that may use ID checks. Must contain 'super_admin'; may add 'reception_admin'. */
  id_approver_roles: Array<'super_admin' | 'reception_admin'>;
  /** How long an approval lasts before everyone renews (ADR-012; 6 by default). */
  verification_validity_months: number;
  expiry_reminder_days: number;
  updated_at: IsoDateTime | null;
  updated_by_name?: string | null; // TODO(contract): DB stores updated_by (UUID); name not in api-design.md
}

export type SettingsPatch = Partial<Omit<Settings, 'updated_at' | 'updated_by_name'>>;

/**
 * `PATCH /admin/settings` response.
 * TODO(contract): api-design.md says the server "warns if active future bookings exist today";
 * the response shape is not defined. Assumed: the updated settings plus optional `warnings`.
 */
export type SettingsPatchResult = Settings & { warnings?: string[] };

/* ───────────────────────────── Sports, courts & slots ───────────────────────────── */

/** A court or table ("court" in the UI; `venues` in the API). */
export interface Venue {
  id: number;
  sport_id: number;
  name: string;
  /** Players per time slot. 1 = whole court, >1 = shared spots. */
  capacity: number;
  is_active: boolean;
  /** Short staff note shown next to a closed court ("Net repair"). */
  maintenance_note?: string | null; // TODO(contract): not in api-design.md / database.md
}

/**
 * `PATCH /admin/venues/{id}?preview=true` (and `/admin/sports/{id}?preview=true`) with
 * `{ "is_active": false }`: what closing it would auto-cancel, without saving.
 */
export interface DeactivationPreview {
  affected_bookings_count: number;
  affected_students_count: number;
}

/** A court in `GET /sports` (active courts only): exactly `{ id, name, capacity }`. */
export interface BookableVenue {
  id: number;
  name: string;
  capacity: number;
}

/** A sport in `GET /sports` (#50): active sports only, each with its active courts. */
export interface BookableSport {
  id: number;
  name: string;
  daily_quota_override: number | null;
  slot_duration_override: number | null;
  venues: BookableVenue[];
}

/** A sport as staff see it (`GET /admin/sports`, includes closed sports and courts). */
export interface Sport {
  id: number;
  name: string;
  is_active: boolean;
  daily_quota_override: number | null;
  slot_duration_override: number | null;
  /** Active courts (`GET /sports`) or all courts (`GET /admin/sports`). */
  venues: Venue[]; // TODO(contract): key name not in api-design.md ("their active courts")
}

export interface SportInput {
  name: string;
  daily_quota_override?: number | null;
  slot_duration_override?: number | null;
  is_active?: boolean;
}

export interface VenueInput {
  sport_id: number;
  name: string;
  /**
   * Integer >= 1; 1 = whole court. Applies to new bookings only. Optional: a court created without
   * one gets 1, and the UI never sends it while every court is a whole court (#61, #152).
   */
  capacity?: number;
  is_active?: boolean;
  maintenance_note?: string | null; // TODO(contract): not in api-design.md
}

/**
 * Per-user slot state computed by the server (booking-engine.md §1):
 * open · last (capacity > 1 and exactly 1 left) · full · mine · blocked · limit · past.
 */
export type SlotState = 'open' | 'last' | 'full' | 'mine' | 'blocked' | 'limit' | 'past';

/** One slot in `GET /slots` (field-for-field from api-design.md). Counts only, never names. */
export interface Slot {
  start: IsoDateTime;
  end: IsoDateTime;
  capacity: number;
  /** CONFIRMED bookings only. */
  booked_count: number;
  spots_left: number;
  state: SlotState;
  is_mine: boolean;
  my_booking_id: string | null;
  /** The block's reason when `state = blocked`, else null. */
  block_reason: string | null;
}

/** Each active court with its slots: `venue_id`, `name`, `capacity`, `slots[]`. */
export interface CourtSlots {
  venue_id: number;
  name: string;
  capacity: number;
  slots: Slot[];
}

/**
 * `GET /slots?sport_id=&date=` (#50). `server_time` is the server's IST clock: the UI uses it for
 * every countdown and never the device clock.
 */
export interface SlotGrid {
  date: IsoDate;
  server_time: IsoDateTime;
  sport_id: number;
  venues: CourtSlots[];
}

/* ───────────────────────────── Bookings & quota ───────────────────────────── */

export type BookingStatus = 'CONFIRMED' | 'CANCELLED_BY_USER' | 'CANCELLED_BY_ADMIN' | 'NO_SHOW';

/**
 * A booking (one player's spot) as returned by `POST /bookings` and `GET /me/bookings`
 * (`BookingOut`, #169: the booking plus the slot's `booked_count` and `capacity`). Times are IST.
 */
export interface Booking {
  id: string;
  user_id: string;
  venue_id: number;
  sport_id: number;
  booking_date: IsoDate;
  start_time: IsoDateTime;
  end_time: IsoDateTime;
  status: BookingStatus;
  /** The caller's own spot in the slot (1..capacity), chosen by the server; never sent by the client. */
  spot_no: number;
  /**
   * Set for every `CANCELLED_BY_ADMIN` booking (database.md): the staff reason, the block's
   * reason, a human-readable cause (access revoked, ID photos deleted, sport/court closed) or the
   * code `VERIFICATION_EXPIRED`. For `CANCELLED_BY_USER` the optional student reason, else null.
   * Show it through `officeReasonForStudent()` (lib/cancellationReason.ts).
   */
  cancellation_reason: string | null;
  /** Not in `BookingOut` (#51): present only on staff mock responses. */
  no_show_at?: IsoDateTime | null;
  created_at: IsoDateTime;
  booked_count: number;
  capacity: number;
  venue_name: string;
  sport_name: string;
  /**
   * Free self-cancel until start − self_cancel_cutoff_mins (allowed only while now < start, so a
   * cutoff of 0 means "any time strictly before the start"); null if self-cancel is off.
   */
  cancel_until?: IsoDateTime | null; // not sent by #51/#52: computed from settings, see cancelInfo()
  /** End of the 3-minute "Undo" grace window (created_at + 3 min, capped at end_time). */
  undo_until?: IsoDateTime | null; // not sent by #51/#52: min(created_at + 3 min, end_time)
}

/** `POST /bookings` body — the client never sends `spot_no`. */
export interface CreateBookingInput {
  venue_id: number;
  start_time: IsoDateTime;
  end_time: IsoDateTime;
}

/** `POST /bookings/{id}/cancel` body. */
export interface CancelBookingInput {
  reason?: string;
}

/**
 * `GET /me/bookings` — active and historical bookings.
 * TODO(contract): wrapper not in api-design.md; assumed `{ upcoming, past }`.
 */
export interface MyBookings {
  upcoming: Booking[];
  past: Booking[];
  /** Server clock, so "Free cancellation until …" never trusts the device clock. */
  server_time?: IsoDateTime; // TODO(contract): not in api-design.md
}

/**
 * `GET /me/quota/today?date=` — "used vs. available quotas".
 * TODO(contract): shape not in api-design.md; assumed below.
 */
export interface Quota {
  date: IsoDate;
  quota_scope: QuotaScope;
  sports: Array<{
    sport_id: number;
    sport_name: string;
    used: number;
    limit: number;
    remaining: number;
  }>;
  /** Filled when quota_scope is per_court. */
  venues: Array<{ venue_id: number; name: string; used: number; limit: number; remaining: number }>;
  max_courts_per_day: number | null;
  courts_used: number;
}

/* ───────────────────────────── Staff: Today / roster ───────────────────────────── */

/** A player in a slot (staff only). Cancelled bookings are not listed. */
export interface RosterPlayer {
  booking_id: string;
  user_id: string;
  full_name: string;
  email: string;
  program: Program | null;
  admission_year: number | null;
  status: 'CONFIRMED' | 'NO_SHOW';
  no_show_at: IsoDateTime | null;
  created_at: IsoDateTime;
}

/** Slot fields shared by the Today board and the roster (api-design.md). */
export interface RosterSlot {
  start: IsoDateTime;
  end: IsoDateTime;
  capacity: number;
  booked_count: number;
  spots_left: number;
  block_reason: string | null;
  /** start + no_show_after_mins — show the No-show button only from this time. */
  no_show_allowed_from: IsoDateTime;
  players: RosterPlayer[];
}

/** `GET /admin/bookings/roster?venue_id=&start=` — one court and slot. */
export interface SlotRoster extends RosterSlot {
  venue_id: number; // TODO(contract): court identification fields not in api-design.md
  name: string; // TODO(contract)
  sport_name: string; // TODO(contract)
}

export interface RosterCourt {
  venue_id: number;
  name: string;
  sport_id: number; // TODO(contract): not in api-design.md
  sport_name: string; // TODO(contract): not in api-design.md
  capacity: number;
  slots: RosterSlot[];
}

/**
 * `GET /admin/bookings/today?date=&sport_id=` — Today board, polled every ~10 s.
 * TODO(contract): wrapper not in api-design.md; assumed `{ date, server_time, venues }`.
 */
export interface TodayBoard {
  date: IsoDate;
  server_time: IsoDateTime;
  venues: RosterCourt[];
}

export type BookingOverrideAction = 'CANCEL' | 'NO_SHOW' | 'UNDO_NO_SHOW';

/**
 * `POST /admin/bookings/{id}/override` body. `reason` must be non-blank for CANCEL (else
 * 400 INVALID_OVERRIDE; it becomes the booking's `cancellation_reason` and is emailed), is
 * optional for NO_SHOW and unused for UNDO_NO_SHOW. If a student's self-cancel or another staff
 * action changed the booking first, the override returns 400 INVALID_OVERRIDE.
 */
export interface BookingOverrideInput {
  action: BookingOverrideAction;
  reason?: string;
}

/** `POST /admin/bookings/manual` body (optional endpoint). */
export interface ManualBookingInput {
  user_id: string;
  venue_id: number;
  start_time: IsoDateTime;
  end_time: IsoDateTime;
  bypass_quota?: boolean;
}

/* ───────────────────────────── Staff: Home ───────────────────────────── */

/** A game in the next slot ("court, start, booked_count / capacity"). */
export interface StartingSoonGame {
  venue_id: number; // TODO(contract): court field names not in api-design.md
  name: string; // TODO(contract)
  sport_name: string; // TODO(contract)
  start: IsoDateTime;
  end: IsoDateTime; // TODO(contract)
  booked_count: number;
  capacity: number;
}

/** One of "the next few blocks" ("courts, time, reason"). */
export interface UpcomingBlock {
  id: string; // TODO(contract): field names not in api-design.md
  venue_names: string[]; // TODO(contract)
  start_time: IsoDateTime;
  end_time: IsoDateTime;
  reason: string;
}

/**
 * `GET /admin/home` — "Needs you now" cards + `today` numbers. Cards the caller's role can't act
 * on are left out: `ids_waiting` only for ID approvers, `upcoming_blocks` only for roles with `block_courts`.
 */
export interface StaffHomeSummary {
  ids_waiting?: number;
  starting_soon: StartingSoonGame[];
  upcoming_blocks?: UpcomingBlock[];
  /** TODO(contract): api-design.md gives these as examples, not exact keys. */
  today: {
    bookings_today: number;
    players_on_court_now: number;
    no_shows_today: number;
    spots_free_today: number;
  };
  server_time: IsoDateTime; // TODO(contract): not in api-design.md
  /** When the longest-waiting student submitted ("Oldest has waited 5 hours"). ID approvers only. */
  oldest_id_waiting_since?: IsoDateTime | null; // TODO(contract): not in api-design.md
}

/* ───────────────────────────── Staff: blocks ───────────────────────────── */

export interface BlockRecurrence {
  weekdays: Weekday[];
  from_date: IsoDate;
  /** Inclusive; span <= max_block_series_days (else 400 INVALID_BLOCK_RANGE). */
  to_date: IsoDate;
}

/** An `admin_blocks` row (`GET /admin/blocks`). */
export interface Block {
  id: string;
  venue_id: number;
  recurrence_group_id: string | null;
  block_date: IsoDate;
  start_time: IsoDateTime;
  end_time: IsoDateTime;
  /** Shown to students on the slot and in the cancellation email. */
  reason: string;
  created_at: IsoDateTime;
  venue_name: string; // TODO(contract): not in api-design.md (DB has venue_id only)
  sport_name: string; // TODO(contract): not in api-design.md
  created_by_name: string; // TODO(contract): DB stores created_by (UUID)
  /** Students whose bookings this block cancelled (and who were emailed) — "3 students told by email". */
  cancelled_students_count?: number; // TODO(contract): not in api-design.md
}

/** `POST /admin/blocks` and `/admin/blocks/preview` body: **either** `dates` **or** `recurrence`. */
export type BlockInput = {
  venue_ids: number[];
  start_time: HhMm;
  end_time: HhMm;
  reason: string;
} & ({ dates: IsoDate[]; recurrence?: never } | { recurrence: BlockRecurrence; dates?: never });

/**
 * `PATCH /admin/blocks/{id}?scope=single|series` — time/reason plus `confirm`.
 * `confirm: false` (the server default) only previews (`BlockUpdatePreview`, nothing saved);
 * `confirm: true` saves and cancels the affected bookings. Use `previewBlockUpdate()` /
 * `updateBlock()` rather than setting it by hand.
 */
export interface BlockUpdateInput {
  start_time?: HhMm;
  end_time?: HhMm;
  reason?: string;
  confirm?: boolean;
}

export type BlockScope = 'single' | 'series';

export interface BlockListParams {
  venue_id?: number;
  from_date?: IsoDate;
  to_date?: IsoDate;
}

/** TODO(contract): the affected-booking item fields are not in api-design.md. */
export interface AffectedBooking {
  booking_id: string;
  user_id: string;
  full_name: string;
  venue_id: number;
  start_time: IsoDateTime;
  end_time: IsoDateTime;
}

/**
 * An existing block the proposed block would overlap (blocks on one court can't overlap).
 * TODO(contract): api-design.md names `block_conflicts` but not its item fields.
 */
export interface BlockConflict {
  block_id: string;
  venue_id: number;
  block_date: IsoDate;
  start_time: IsoDateTime;
  end_time: IsoDateTime;
  reason: string;
}

/**
 * `POST /admin/blocks/preview` — read-only clash check (200, writes nothing): who would be
 * cancelled ("Block & cancel 5 bookings"), whether the block can be created, and any existing
 * blocks it overlaps.
 */
export interface BlockPreview {
  affected_bookings_count: number;
  affected_students_count: number;
  bookings: AffectedBooking[]; // TODO(contract): key name not in api-design.md ("the affected bookings")
  /** False whenever `block_conflicts` is non-empty (saving would return 409 SLOT_UNAVAILABLE). */
  can_create: boolean;
  /** Existing blocks the new block would overlap. */
  block_conflicts: BlockConflict[];
}

/** `PATCH /admin/blocks/{id}` with `confirm: false` — read-only edit preview (200, writes nothing). */
export interface BlockUpdatePreview {
  affected_bookings_count: number;
  affected_students_count: number;
  bookings: AffectedBooking[]; // TODO(contract): key name not in api-design.md
  /** False whenever `block_conflicts` is non-empty (the edit overlaps another block on that court). */
  can_update: boolean;
  block_conflicts: BlockConflict[];
}

/* ───────────────────────────── Staff: staff & roles ───────────────────────────── */

/** `GET /admin/staff` row. "Not signed in yet" = `last_sign_in_at === null`. */
export interface StaffMember {
  id: string;
  email: string;
  /** Null until their first Google sign-in. */
  full_name: string | null;
  role: StaffRole;
  last_sign_in_at: IsoDateTime | null;
  created_at: IsoDateTime;
}

/** `POST /admin/staff` — role defaults to view_only (least privilege). */
export interface AddStaffInput {
  email: string;
  role?: StaffRole;
}

/** `PATCH /admin/staff/{id}` */
export interface UpdateStaffInput {
  role: StaffRole;
}

/* ───────────────────────────── Staff: history & audit ───────────────────────────── */

/**
 * A row of `GET /admin/bookings/history`. api-design.md names `status`, `cancellation_reason`
 * and "when and by whom a no-show was marked"; the other column names are
 * TODO(contract): not in api-design.md.
 */
export interface HistoryRow {
  booking_id: string;
  booking_date: IsoDate;
  start_time: IsoDateTime;
  end_time: IsoDateTime;
  sport_id: number;
  sport_name: string;
  venue_id: number;
  venue_name: string;
  user_id: string;
  full_name: string;
  email: string;
  program: Program | null;
  admission_year: number | null;
  status: BookingStatus;
  cancellation_reason: string | null;
  no_show_at: IsoDateTime | null;
  no_show_by_name: string | null;
  created_at: IsoDateTime;
}

/** `GET /admin/bookings/history` query (format is added by the endpoint helpers). */
export interface HistoryParams {
  user_id?: string;
  sport_id?: number;
  venue_id?: number;
  /** A list is sent as repeated `status=` params ("Cancelled" = both cancelled statuses). */
  status?: BookingStatus | BookingStatus[]; // TODO(contract): api-design.md shows a single status
  from_date?: IsoDate;
  to_date?: IsoDate;
  q?: string;
  page?: number;
  page_size?: number;
}

/** TODO(contract): `user_summary` fields not in api-design.md. */
export interface HistoryUserSummary {
  bookings: number;
  cancellations: number;
  no_shows: number;
}

export interface HistoryPage extends Page<HistoryRow> {
  /** Present when filtered by `user_id`. */
  user_summary?: HistoryUserSummary;
}

export type ExportFormat = 'csv' | 'xlsx';

/** An `audit_logs` row (`GET /admin/audit-logs`). */
export interface AuditEntry {
  id: string;
  actor_id: string | null;
  /** TODO(contract): action_type values are not enumerated in the docs. */
  action_type: string;
  target_type: string;
  target_id: string;
  /** Before/after values and extra context. */
  details: {
    before?: Record<string, unknown>;
    after?: Record<string, unknown>;
    reason?: string;
    [key: string]: unknown;
  };
  created_at: IsoDateTime;
  /** Null for a system action (CLI, worker sweeps): `audit_logs.actor_id` is nullable. */
  actor_name: string | null; // TODO(contract): not in api-design.md (DB has actor_id)
  /** One plain-English line ("Ravi Kumar approved Aarav Patel's ID"). */
  summary: string; // TODO(contract): not in api-design.md
}

/** `GET /admin/audit-logs` query. */
export interface AuditParams {
  actor_id?: string;
  action_type?: string;
  from_date?: IsoDate;
  to_date?: IsoDate;
  page?: number;
  page_size?: number;
}

/**
 * `GET /admin/analytics?from_date=&to_date=` (charts on History & export).
 * TODO(contract): api-design.md lists the contents in prose; exact keys assumed.
 */
export interface Analytics {
  pending_approvals_count: number;
  monthly_totals: Array<{ month: string; bookings: number; no_shows: number }>;
  by_court: Array<{ venue_id: number; name: string; bookings: number; utilization_pct: number }>;
  by_hour: Array<{ hour: number; bookings: number }>;
  by_weekday: Array<{ weekday: Weekday; bookings: number }>;
  active_users_per_month: Array<{ month: string; users: number }>;
  new_users_per_month: Array<{ month: string; users: number }>;
}

/* ───────────────────────────── Errors ───────────────────────────── */

/**
 * Error codes from docs/04-engineering/error-handling.md (the backend `ErrorCode` enum), plus
 * the codes the client produces itself: TIMEOUT, PAYLOAD_TOO_LARGE (nginx 413), NETWORK_ERROR,
 * UNKNOWN_ERROR.
 */
export type KnownApiErrorCode =
  | 'UNAUTHENTICATED'
  | 'DOMAIN_RESTRICTED'
  | 'ACCOUNT_UNVERIFIED'
  | 'CSRF_FAILED'
  | 'FEATURE_DISABLED'
  | 'FORBIDDEN'
  | 'FORBIDDEN_ROLE'
  | 'NOT_FOUND'
  | 'INVALID_WINDOW'
  | 'CANCELLATION_WINDOW_CLOSED'
  | 'INVALID_OVERRIDE'
  | 'NO_SHOW_TOO_EARLY'
  | 'INVALID_SETTINGS'
  | 'INVALID_ONBOARDING'
  | 'VERIFICATION_EXPIRY_REQUIRED'
  | 'INVALID_BLOCK_RANGE'
  | 'INVALID_ID_CARD_FILE'
  | 'QUOTA_EXCEEDED'
  | 'ALREADY_BOOKED_THIS_SLOT'
  | 'SLOT_FULL'
  | 'SLOT_UNAVAILABLE'
  | 'SPORT_INACTIVE'
  | 'ALREADY_STAFF'
  | 'LAST_SUPER_ADMIN'
  | 'INVALID_STATUS_TRANSITION'
  | 'ID_PHOTOS_CHANGED'
  | 'DUPLICATE_RESOURCE'
  | 'RATE_LIMITED'
  /* framework-level codes (error-handling.md) */
  | 'METHOD_NOT_ALLOWED'
  | 'VALIDATION_ERROR'
  | 'SERVICE_UNAVAILABLE'
  | 'SERVER_ERROR'
  /* produced by the client (not sent by the API) */
  | 'TIMEOUT'
  | 'PAYLOAD_TOO_LARGE'
  | 'NETWORK_ERROR'
  | 'UNKNOWN_ERROR';

/** Unknown server codes still type-check (forward compatible). */
export type ApiErrorCode = KnownApiErrorCode | (string & {});

/** Error envelope sent by the API: `{ "error_code": "...", "message": "..." }`. */
export interface ApiErrorBody {
  error_code: ApiErrorCode;
  message: string;
}
