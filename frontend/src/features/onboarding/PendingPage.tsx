import { Check, Hourglass, Mail, Pencil } from 'lucide-react';
import { type ReactNode } from 'react';
import { useSession } from '@/auth/useSession';
import { ButtonLink, Card } from '@/components/ui';
import { cn } from '@/lib/cn';
import { ActionBar } from './ActionBar';
import { useMeRecheck } from './queries';
import { formatSentAt } from './sentAt';
import { StatusHero } from './StatusHero';

type StepState = 'done' | 'current' | 'todo';

/** S04 — Waiting for approval: timeline + "We'll email you". Moves on by itself once approved. */
export default function PendingPage() {
  const { me } = useSession();
  // Re-check GET /me every 30 s and on focus: once approved, the guard sends the student to /book.
  useMeRecheck();
  if (!me) return null;

  return (
    <div>
      <StatusHero icon={Hourglass} tone="gold" title="We're checking your ID">
        The sports office looks at every ID card by hand. You can book as soon as they approve it.
      </StatusHero>

      <Card as="section" padding="lg" className="mt-6" aria-label="Progress">
        <ol>
          <TimelineStep
            state="done"
            title="Sent"
            detail={me.id_card_uploaded_at ? formatSentAt(me.id_card_uploaded_at) : undefined}
          />
          <TimelineStep
            state="current"
            title="Sports office checks your ID"
            detail="Usually within 1 working day"
          />
          <TimelineStep state="todo" title="You can book courts" detail="We'll email you" last />
        </ol>
      </Card>

      <p className="mt-5 flex gap-3 rounded-xl bg-blue-tint p-4 text-ink">
        <Mail aria-hidden="true" size={22} strokeWidth={2} className="mt-0.5 shrink-0 text-blue" />
        <span>
          We&apos;ll email <span className="font-semibold break-all">{me.email}</span> the moment
          you&apos;re approved. You can close this page.
        </span>
      </p>

      <ActionBar>
        <ButtonLink to="/onboarding/details" variant="secondary" fullWidth leadingIcon={Pencil}>
          Change my details or photos
        </ButtonLink>
      </ActionBar>
    </div>
  );
}

const STATE_WORDS: Record<StepState, string> = {
  done: 'Done',
  current: 'In progress',
  todo: 'Not yet',
};

function TimelineStep({
  state,
  title,
  detail,
  last = false,
}: {
  state: StepState;
  title: string;
  detail?: ReactNode;
  last?: boolean;
}) {
  return (
    <li aria-current={state === 'current' ? 'step' : undefined} className="relative flex gap-4">
      <div className="flex flex-col items-center">
        <span
          aria-hidden="true"
          className={cn(
            'flex size-8 shrink-0 items-center justify-center rounded-full',
            state === 'done' && 'bg-green text-white',
            state === 'current' && 'bg-gold',
            state === 'todo' && 'border-2 border-line-strong bg-white',
          )}
        >
          {state === 'done' && <Check size={18} strokeWidth={3} />}
          {state === 'current' && <span className="size-2.5 rounded-full bg-white" />}
        </span>
        {!last && (
          <span
            aria-hidden="true"
            className={cn('w-0.5 flex-1', state === 'done' ? 'bg-green' : 'bg-line')}
          />
        )}
      </div>
      <div className={cn('min-w-0', !last && 'pb-6')}>
        <p className={cn('text-lg font-bold', state === 'todo' ? 'text-slate' : 'text-ink')}>
          {title}
          <span className="sr-only"> ({STATE_WORDS[state]})</span>
        </p>
        {detail && <p className="text-[0.9375rem] text-slate">{detail}</p>}
      </div>
    </li>
  );
}
