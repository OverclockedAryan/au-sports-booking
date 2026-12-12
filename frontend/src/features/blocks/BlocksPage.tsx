import { CalendarCheck, History, Plus } from 'lucide-react';
import { useState } from 'react';
import { Banner, Button, EmptyState, PageHeader, Sheet, Skeleton } from '@/components/ui';
import { getErrorMessage } from '@/lib/api/errors';
import { addDays } from '@/lib/time';
import { BlockCard } from './BlockCard';
import { groupBlocks, type BlockGroup } from './blockModel';
import { BlockPanel } from './BlockPanel';
import { EditBlockForm } from './EditBlockForm';
import { useBlockRules, useCourts } from './hooks';
import { NewBlockForm } from './NewBlockForm';
import { NewBlockWizard } from './NewBlockWizard';
import { useBlocks } from './queries';
import { RemoveBlockSheet } from './RemoveBlockSheet';
import { useIsDesktop } from './useIsDesktop';

type Mode = { kind: 'list' } | { kind: 'new' } | { kind: 'edit'; group: BlockGroup };

/**
 * AD04, AM07, AM08, AM09 — Block courts (Super admin + Reception admin).
 * Desktop: "Coming up" cards with the New block panel on the right. Mobile: the list with one
 * "New block" button that opens the 3-step wizard; editing opens a sheet.
 */
export default function BlocksPage() {
  const isDesktop = useIsDesktop();
  const rules = useBlockRules();
  const courts = useCourts();
  const [mode, setMode] = useState<Mode>(() => (isDesktop ? { kind: 'new' } : { kind: 'list' }));
  const [removing, setRemoving] = useState<BlockGroup | null>(null);
  const [showPast, setShowPast] = useState(false);

  const upcoming = useBlocks({ from_date: rules.today });
  const past = useBlocks(
    { from_date: addDays(rules.today, -30), to_date: addDays(rules.today, -1) },
    { enabled: showPast },
  );
  const serverNow = rules.serverTime ? Date.parse(rules.serverTime) : undefined;
  const groups = groupBlocks(
    (upcoming.data ?? []).filter(
      (b) => serverNow === undefined || Date.parse(b.end_time) > serverNow,
    ),
  );
  const pastGroups = groupBlocks(past.data ?? []).reverse();

  const close = () => setMode({ kind: 'list' });
  const panelOpen = isDesktop && mode.kind !== 'list';

  const newForm =
    mode.kind === 'new' && courts.sports.length > 0 ? (
      isDesktop ? (
        <BlockPanel title="New block" onClose={close}>
          <NewBlockForm
            key="new"
            sports={courts.sports}
            rules={rules}
            venueName={courts.venueName}
            onClose={close}
          />
        </BlockPanel>
      ) : (
        <NewBlockWizard
          sports={courts.sports}
          rules={rules}
          venueName={courts.venueName}
          venueShortName={courts.venueShortName}
          onClose={close}
        />
      )
    ) : null;

  const editForm =
    mode.kind === 'edit' ? (
      isDesktop ? (
        <BlockPanel title="Edit block" onClose={close}>
          <EditBlockForm
            key={mode.group.key}
            group={mode.group}
            rules={rules}
            venueName={courts.venueName}
            onClose={close}
          />
        </BlockPanel>
      ) : (
        <Sheet open onClose={close} title="Edit block" size="lg">
          <EditBlockForm
            group={mode.group}
            rules={rules}
            venueName={courts.venueName}
            onClose={close}
          />
        </Sheet>
      )
    ) : null;

  return (
    <div>
      <PageHeader
        title="Block courts"
        subtitle={
          isDesktop
            ? 'Close courts for practice, events or repairs. Students who had booked get an email with your reason.'
            : 'Close courts for practice, events or repairs.'
        }
        actions={
          isDesktop && mode.kind === 'list' ? (
            <Button leadingIcon={Plus} onClick={() => setMode({ kind: 'new' })}>
              New block
            </Button>
          ) : undefined
        }
      />

      {!isDesktop && (
        <Button
          fullWidth
          leadingIcon={Plus}
          onClick={() => setMode({ kind: 'new' })}
          className="mb-5 min-h-14 text-lg"
        >
          New block
        </Button>
      )}

      {courts.error ? (
        <Banner tone="danger" className="mb-4" text={getErrorMessage(courts.error)} />
      ) : null}

      <div
        className={
          panelOpen
            ? 'grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,34rem)]'
            : 'max-w-3xl'
        }
      >
        <section aria-labelledby="blocks-coming-up" className="min-w-0">
          <h2 id="blocks-coming-up" className="mb-3 text-lg font-bold text-ink">
            Coming up
          </h2>
          {upcoming.isPending ? (
            <div className="flex flex-col gap-3" aria-busy="true">
              <Skeleton className="h-32 rounded-xl" />
              <Skeleton className="h-32 rounded-xl" />
            </div>
          ) : upcoming.error ? (
            <Banner
              tone="danger"
              title="We couldn't load the blocks"
              text={getErrorMessage(upcoming.error)}
              action={
                <Button size="sm" variant="secondary" onClick={() => void upcoming.refetch()}>
                  Try again
                </Button>
              }
            />
          ) : groups.length === 0 ? (
            <EmptyState
              icon={CalendarCheck}
              title="No blocks coming up"
              text="Every open court can be booked. Add a block to close courts for practice, events or repairs."
            />
          ) : (
            <ul className="flex flex-col gap-3">
              {groups.map((group) => (
                <BlockCard
                  key={group.key}
                  group={group}
                  now={serverNow}
                  opening={rules.opening}
                  closing={rules.closing}
                  onEdit={() => setMode({ kind: 'edit', group })}
                  onRemove={() => setRemoving(group)}
                />
              ))}
            </ul>
          )}

          <div className="mt-6">
            {!showPast ? (
              <Button
                variant="ghost"
                size="sm"
                leadingIcon={History}
                onClick={() => setShowPast(true)}
              >
                Show past blocks (last 30 days)
              </Button>
            ) : (
              <section aria-labelledby="blocks-past">
                <h2 id="blocks-past" className="mb-3 text-lg font-bold text-ink">
                  Past 30 days
                </h2>
                {past.isPending ? (
                  <Skeleton className="h-24 rounded-xl" />
                ) : pastGroups.length === 0 ? (
                  <p className="text-slate">No blocks in the last 30 days.</p>
                ) : (
                  <ul className="flex flex-col gap-3 opacity-90">
                    {pastGroups.map((group) => (
                      <BlockCard
                        key={group.key}
                        group={group}
                        now={serverNow}
                        opening={rules.opening}
                        closing={rules.closing}
                      />
                    ))}
                  </ul>
                )}
              </section>
            )}
          </div>
        </section>

        {panelOpen && (
          <div className="min-w-0">
            {newForm ?? editForm ?? <Skeleton className="h-96 rounded-2xl" />}
          </div>
        )}
      </div>

      {!isDesktop && (newForm ?? editForm)}
      {removing && <RemoveBlockSheet group={removing} onClose={() => setRemoving(null)} />}
    </div>
  );
}
