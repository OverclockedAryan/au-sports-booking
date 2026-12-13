import { CalendarClock, IdCard, TriangleAlert } from 'lucide-react';
import { useSession } from '@/auth/useSession';
import { ButtonLink, Card } from '@/components/ui';
import { renewalEvery } from '@/lib/renewal';
import { formatLongDate, istDateTime } from '@/lib/time';
import { ActionBar } from './ActionBar';
import { StatusHero } from './StatusHero';

const STEPS = [
  'Check your programme and year',
  'Photograph both sides of your ID',
  'Staff approve, usually within 1 working day',
];

const dayMonth = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'Asia/Kolkata',
  day: 'numeric',
  month: 'long',
});

/**
 * S13 — Access ended: the date, what happened to bookings, 3 steps and one button into the
 * pre-filled re-verify flow (/onboarding/details → /onboarding/photos).
 */
export default function ReverifyPage() {
  const { me } = useSession();
  if (!me) return null;
  // `expired_on` comes with #43; until it is on /me, `verified_until` is the same date.
  const endedOn = me.expired_on ?? me.verified_until;
  const cancelledCount = me.cancelled_after_expiry_count ?? 0;

  return (
    <div>
      <StatusHero icon={CalendarClock} tone="neutral" title="Time to re-check your ID">
        {endedOn ? (
          <>
            Your booking access ended on{' '}
            <time dateTime={endedOn} className="font-semibold text-charcoal">
              {formatLongDate(endedOn)}
            </time>
            .
          </>
        ) : (
          'Your booking access has ended.'
        )}{' '}
        Everyone renews their ID check {renewalEvery(me.settings.verification_validity_months)}, so
        courts stay for current AU students.
      </StatusHero>

      {cancelledCount > 0 && endedOn && (
        <p className="mt-6 flex gap-3 rounded-xl bg-amber-tint p-4 text-ink">
          <TriangleAlert
            aria-hidden="true"
            size={22}
            strokeWidth={2}
            className="mt-0.5 shrink-0 text-amber"
          />
          <span>
            Bookings after {dayMonth.format(new Date(istDateTime(endedOn, '12:00')))} were
            cancelled. You can book again as soon as staff approve your new photos.
          </span>
        </p>
      )}

      <Card as="section" padding="lg" className="mt-5" aria-labelledby="reverify-steps-title">
        <h2 id="reverify-steps-title" className="text-lg font-bold text-ink">
          Takes about 1 minute
        </h2>
        <ol className="mt-3 flex flex-col gap-3">
          {STEPS.map((step, index) => (
            <li key={step} className="flex items-center gap-3 text-[1.0625rem] text-ink">
              <span
                aria-hidden="true"
                className="flex size-8 shrink-0 items-center justify-center rounded-full bg-au-red-tint text-[0.9375rem] font-bold text-au-red"
              >
                {index + 1}
              </span>
              {step}
            </li>
          ))}
        </ol>
      </Card>

      <ActionBar>
        <ButtonLink to="/onboarding/details" fullWidth leadingIcon={IdCard}>
          Re-check my ID
        </ButtonLink>
      </ActionBar>
    </div>
  );
}
