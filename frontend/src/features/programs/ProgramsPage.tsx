import { GraduationCap, Pencil, Plus } from 'lucide-react';
import { useState } from 'react';
import {
  Banner,
  Button,
  Card,
  EmptyState,
  PageHeader,
  Skeleton,
  Tag,
  Toggle,
  useToast,
} from '@/components/ui';
import { getErrorMessage } from '@/lib/api/errors';
import type { Program } from '@/lib/api/types';
import { cn } from '@/lib/cn';
import { ProgramSheet } from './ProgramSheet';
import { useAdminPrograms, useUpdatePrograms } from './queries';

/**
 * Programmes (Super admin; no wireframe — follows AD07/AD08 patterns): just the names students pick
 * at sign-up. They don't change how long access lasts (everyone renews, ADR-012); switching one off
 * hides it from sign-up only.
 */
export default function ProgramsPage() {
  const toast = useToast();
  const programs = useAdminPrograms();
  const update = useUpdatePrograms();
  const [sheet, setSheet] = useState<{ program?: Program } | null>(null);

  const list = [...(programs.data ?? [])].sort(
    (a, b) =>
      Number(b.is_active ?? true) - Number(a.is_active ?? true) || a.name.localeCompare(b.name),
  );

  function setActive(program: Program, active: boolean) {
    update.mutate([{ id: program.id, input: { is_active: active } }], {
      onSuccess: () =>
        toast.show({
          tone: 'success',
          message: active
            ? `${program.name} is back in the sign-up list.`
            : `${program.name} is hidden from sign-up. Students already on it are not affected.`,
        }),
    });
  }

  return (
    <div>
      <PageHeader
        title="Programmes"
        subtitle="The programmes students pick when they sign up. A programme doesn't change how long access lasts: everyone renews their ID check on the same schedule (Booking rules)."
        actions={
          <Button variant="secondary" leadingIcon={Plus} onClick={() => setSheet({})}>
            Add a programme
          </Button>
        }
      />
      {update.error ? (
        <Banner
          tone="danger"
          className="mb-5"
          title="Not saved"
          text={getErrorMessage(update.error)}
        />
      ) : null}

      {programs.isPending ? (
        <Skeleton className="h-64 rounded-xl" />
      ) : programs.error ? (
        <Banner
          tone="danger"
          title="We couldn't load the programmes"
          text={getErrorMessage(programs.error)}
          action={
            <Button size="sm" variant="secondary" onClick={() => void programs.refetch()}>
              Try again
            </Button>
          }
        />
      ) : list.length === 0 ? (
        <EmptyState
          icon={GraduationCap}
          title="No programmes yet"
          text="Add the programmes students can pick when they sign up."
        />
      ) : (
        <Card padding="none" className="overflow-hidden">
          <ul>
            {list.map((program, index) => {
              const active = program.is_active ?? true;
              return (
                <li
                  key={program.id}
                  className={cn(
                    'grid grid-cols-[minmax(0,1fr)_auto] items-center gap-3 px-4 py-3 md:grid-cols-[minmax(10rem,1fr)_auto_auto] md:px-5',
                    index > 0 && 'border-t border-line',
                    !active && 'bg-offwhite/60',
                  )}
                >
                  <div className="col-start-1 row-start-1 flex min-w-0 flex-wrap items-center gap-2">
                    <p className="font-semibold text-ink">{program.name}</p>
                    {!active && <Tag size="sm">Hidden from sign-up</Tag>}
                  </div>
                  <button
                    type="button"
                    onClick={() => setSheet({ program })}
                    aria-label={`Rename ${program.name}`}
                    className="col-start-1 row-start-2 inline-flex min-h-11 w-fit items-center gap-1.5 rounded-lg px-2 font-semibold text-au-red hover:bg-au-red-tint md:col-start-2 md:row-start-1"
                  >
                    <Pencil aria-hidden="true" size={16} strokeWidth={2} />
                    Rename
                  </button>
                  <Toggle
                    checked={active}
                    onChange={(on) => setActive(program, on)}
                    label={`${program.name} shown at sign-up`}
                    hideLabel
                    stateLabels={{ on: 'Shown', off: 'Hidden' }}
                    className="col-start-2 row-start-1 md:col-start-3"
                  />
                </li>
              );
            })}
          </ul>
        </Card>
      )}

      {sheet && <ProgramSheet program={sheet.program} onClose={() => setSheet(null)} />}
    </div>
  );
}
