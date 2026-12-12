import { ArrowRight, Info, Lock, RefreshCw } from 'lucide-react';
import { useRef, useState, type FormEvent } from 'react';
import { flushSync } from 'react-dom';
import { useLocation, useNavigate } from 'react-router';
import { useSession } from '@/auth/useSession';
import { Avatar, Banner, Button, PageHeader, Select, Skeleton } from '@/components/ui';
import { usePrograms } from '@/lib/api/queries';
import type { Me, Program } from '@/lib/api/types';
import { toIstDateString } from '@/lib/time';
import { ActionBar } from './ActionBar';
import { admissionYears, currentDetails, saveDetailsDraft } from './draft';

interface DetailsErrors {
  program?: string;
  year?: string;
}

/** S02 — Your details (step 1 of 2): programme + admission year; name/email from Google. */
export default function DetailsPage() {
  const { me } = useSession();
  if (!me) return null;
  return <DetailsForm me={me} />;
}

function DetailsForm({ me }: { me: Me }) {
  const currentYear = Number(toIstDateString().slice(0, 4));
  const navigate = useNavigate();
  const { signOut } = useSession();
  const programsQuery = usePrograms();
  const notice = (useLocation().state as { notice?: unknown } | null)?.notice;
  const [initial] = useState(() => currentDetails(me));
  const [programId, setProgramId] = useState(
    initial.program_id === undefined ? '' : String(initial.program_id),
  );
  // A saved year outside the range the API accepts counts as "not chosen".
  const [year, setYear] = useState(() =>
    initial.admission_year !== undefined &&
    admissionYears(currentYear).includes(initial.admission_year)
      ? String(initial.admission_year)
      : '',
  );
  const [errors, setErrors] = useState<DetailsErrors>({});
  const programRef = useRef<HTMLSelectElement>(null);
  const yearRef = useRef<HTMLSelectElement>(null);

  const programs: Program[] = programsQuery.data ?? [];
  const years = admissionYears(currentYear);
  // A saved programme that is no longer offered counts as "not chosen".
  const programValue = programs.some((p) => String(p.id) === programId) ? programId : '';

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!programsQuery.data) return;
    const next: DetailsErrors = {};
    if (!programValue) next.program = 'Choose your programme';
    if (!year) next.year = 'Choose the year you joined AU';
    if (next.program || next.year) {
      flushSync(() => setErrors(next));
      (next.program ? programRef : yearRef).current?.focus();
      return;
    }
    saveDetailsDraft({ program_id: Number(programValue), admission_year: Number(year) });
    void navigate('/onboarding/photos');
  }

  return (
    <form noValidate onSubmit={handleSubmit}>
      <PageHeader
        title="Tell us about your course"
        subtitle="Sports office staff check this against your ID card. It also decides how long your access lasts."
      />

      {typeof notice === 'string' && notice && (
        // A danger Banner is already role="alert"; a second one would announce it twice.
        <Banner tone="danger" className="mb-4" title="Check your details" text={notice} />
      )}

      <div className="flex items-center gap-4 rounded-xl bg-offwhite p-4">
        <Avatar name={me.full_name} tone="gold" size="lg" />
        <div className="min-w-0 flex-1">
          <p className="truncate text-lg font-semibold text-ink">{me.full_name}</p>
          <p className="truncate text-[0.9375rem] text-slate">{me.email}</p>
        </div>
        <Lock aria-hidden="true" size={24} strokeWidth={2} className="shrink-0 text-slate" />
        <span className="sr-only">From your Google account, can&apos;t be changed here.</span>
      </div>

      <div className="mt-6 flex flex-col gap-6">
        {programsQuery.isPending ? (
          <div aria-busy="true" className="flex flex-col gap-2">
            <p className="font-semibold text-ink">Your programme</p>
            <Skeleton className="h-12 rounded-lg" />
            <span className="sr-only">Loading programmes</span>
          </div>
        ) : programsQuery.isError ? (
          <Banner
            tone="danger"
            title="We couldn't load the list of programmes."
            text="Check your connection and try again."
            action={
              <Button
                size="sm"
                variant="secondary"
                leadingIcon={RefreshCw}
                onClick={() => void programsQuery.refetch()}
              >
                Try again
              </Button>
            }
          />
        ) : programs.length === 0 ? (
          <p className="rounded-xl bg-offwhite p-4 text-ink">
            Programmes haven&apos;t been set up yet. Please try again later or visit the sports
            office.
          </p>
        ) : (
          <Select
            ref={programRef}
            label="Your programme"
            placeholder="Choose a programme"
            required
            value={programValue}
            error={errors.program}
            onChange={(event) => {
              setProgramId(event.target.value);
              setErrors((current) => ({ ...current, program: undefined }));
            }}
            options={programs.map((p) => ({ value: String(p.id), label: p.name }))}
          />
        )}

        <Select
          ref={yearRef}
          label="Year you joined AU"
          hint='The year on your ID card, e.g. "Batch 2024".'
          placeholder="Choose a year"
          required
          value={year}
          error={errors.year}
          onChange={(event) => {
            setYear(event.target.value);
            setErrors((current) => ({ ...current, year: undefined }));
          }}
          options={years.map((y) => ({ value: String(y), label: String(y) }))}
        />

        <p className="flex gap-3 rounded-xl bg-gold-tint p-4 text-ink">
          <Info
            aria-hidden="true"
            size={22}
            strokeWidth={2}
            className="mt-0.5 shrink-0 text-gold-dark"
          />
          Your name and email come from your AU Google account, so you don&apos;t need to type them.
        </p>

        <p className="text-center text-[0.9375rem] text-slate">
          Not {me.full_name.split(' ')[0]}?{' '}
          <button
            type="button"
            onClick={() => void signOut()}
            className="min-h-11 rounded-md px-1 font-semibold text-au-red underline-offset-2 hover:underline"
          >
            Sign out
          </button>
        </p>
      </div>

      <ActionBar>
        <Button
          type="submit"
          fullWidth
          trailingIcon={ArrowRight}
          disabled={programsQuery.isError || programs.length === 0}
        >
          Next: ID card photos
        </Button>
      </ActionBar>
    </form>
  );
}
