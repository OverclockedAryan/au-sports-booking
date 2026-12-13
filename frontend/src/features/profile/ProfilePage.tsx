import {
  BadgeCheck,
  CalendarCheck,
  CalendarDays,
  CalendarRange,
  CircleHelp,
  Clock,
  GraduationCap,
  LandPlot,
  LogOut,
  Timer,
  Undo2,
  Users,
  type LucideIcon,
} from 'lucide-react';
import { useSession } from '@/auth/useSession';
import { Avatar, Button, Card, Skeleton, Tag } from '@/components/ui';
import { useQuota, useSports } from '@/lib/api/queries';
import type { Me } from '@/lib/api/types';
import { renewalEvery } from '@/lib/renewal';
import { formatLongDate } from '@/lib/time';
import { bookingRules, type RuleId } from './bookingRules';

const RULE_ICONS: Record<RuleId, LucideIcon> = {
  quota: CalendarCheck,
  courts: CalendarCheck,
  duration: Clock,
  hours: CalendarRange,
  cancel: Undo2,
  arrive: Timer,
  players: Users,
  'whole-court': LandPlot,
};

/**
 * Where to get help in person.
 * TODO(contract): not in settings or GET /me; copy from wireframe S12 until it is configurable.
 */
const HELP_LINE = 'Help: Sports office, ground floor, SAC';

/** S12 — Profile & rules: who you are, your ID check, the booking rules as sentences, Sign out. */
export default function ProfilePage() {
  const { me, signOut } = useSession();
  if (!me) return null;

  return (
    <div className="mx-auto max-w-xl">
      <header className="flex items-center gap-4">
        <Avatar name={me.full_name} tone="gold" size="lg" className="size-16 text-xl" />
        <div className="min-w-0">
          <h1 className="truncate text-2xl leading-tight font-bold text-ink">
            <span className="sr-only">Profile: </span>
            {me.full_name}
          </h1>
          <p className="truncate text-slate">{me.email}</p>
        </div>
      </header>

      <IdCheckCard me={me} />
      <RulesCard me={me} />

      <p className="mt-6 flex items-center gap-2.5 font-semibold text-au-red">
        <CircleHelp aria-hidden="true" size={24} strokeWidth={2} className="shrink-0" />
        {HELP_LINE}
      </p>

      <Button
        variant="secondary"
        fullWidth
        leadingIcon={LogOut}
        className="mt-6"
        onClick={() => void signOut()}
      >
        Sign out
      </Button>
    </div>
  );
}

function IdCheckCard({ me }: { me: Me }) {
  return (
    <Card as="section" padding="lg" className="mt-6" aria-label="Your ID check">
      <Tag tone="green" icon={BadgeCheck}>
        ID approved
      </Tag>
      <dl className="mt-4 flex flex-col gap-3">
        <div className="flex items-center justify-between gap-4">
          <dt className="flex items-center gap-2.5 text-slate">
            <CalendarDays aria-hidden="true" size={22} strokeWidth={2} className="shrink-0" />
            Your ID check is valid until
          </dt>
          <dd className="text-right font-semibold text-ink">
            {me.verified_until ? (
              <time dateTime={me.verified_until}>{formatLongDate(me.verified_until)}</time>
            ) : (
              'No end date'
            )}
          </dd>
        </div>
        <div className="flex items-center justify-between gap-4">
          <dt className="flex items-center gap-2.5 text-slate">
            <GraduationCap aria-hidden="true" size={22} strokeWidth={2} className="shrink-0" />
            Programme
          </dt>
          <dd className="text-right font-semibold text-ink">
            {[me.program?.name, me.admission_year ? `joined ${me.admission_year}` : null]
              .filter(Boolean)
              .join(' · ') || '—'}
          </dd>
        </div>
      </dl>
      {/* TODO(contract): expiry_reminder_days isn't in GET /me settings, so no day count here. */}
      <p className="mt-3 text-[0.9375rem] text-slate">
        Everyone renews their ID check {renewalEvery(me.settings.verification_validity_months)}.
        {me.verified_until && " We'll email you a reminder before yours ends."}
      </p>
    </Card>
  );
}

function RulesCard({ me }: { me: Me }) {
  const quota = useQuota();
  const sports = useSports();
  const loading = quota.isPending || sports.isPending;
  const rules = bookingRules({ settings: me.settings, quota: quota.data, sports: sports.data });

  return (
    <Card as="section" padding="lg" className="mt-4" aria-labelledby="booking-rules-title">
      <h2 id="booking-rules-title" className="text-lg font-bold text-ink">
        How booking works
      </h2>
      <ul className="mt-3 flex flex-col gap-3" aria-busy={loading || undefined}>
        {rules.map((rule) => {
          const Icon = RULE_ICONS[rule.id];
          return (
            <li key={rule.key} className="flex items-start gap-3 text-[1.0625rem] text-ink">
              <Icon
                aria-hidden="true"
                size={22}
                strokeWidth={2}
                className="mt-0.5 shrink-0 text-charcoal"
              />
              {rule.text}
            </li>
          );
        })}
      </ul>
      {loading && <Skeleton lines={2} className="mt-3" />}
    </Card>
  );
}
