import { LandPlot, Pencil, Plus } from 'lucide-react';
import { useState } from 'react';
import {
  Banner,
  Button,
  EmptyState,
  PageHeader,
  Skeleton,
  Tag,
  Toggle,
  useToast,
} from '@/components/ui';
import { getErrorMessage } from '@/lib/api/errors';
import { useSettings } from '@/lib/api/queries';
import type { Sport } from '@/lib/api/types';
import { CloseConfirmSheet, type CloseTarget } from './CloseConfirmSheet';
import { CourtRow } from './CourtRow';
import { CourtSheet, type CourtSheetMode } from './CourtSheet';
import { useAdminSports, useUpdateSport, useUpdateVenues } from './queries';
import { SportSheet } from './SportSheet';

/**
 * AD07, AM11 — Courts & spots (Super admin). Opening / closing a court or sport saves straight away
 * (closing asks first, because it cancels future bookings and emails those students). Every court
 * is a whole court for now (decision #61): the players-per-slot control is hidden (#152).
 */
export default function VenuesPage() {
  const toast = useToast();
  const sports = useAdminSports();
  const { data: settings } = useSettings();
  const updateVenues = useUpdateVenues();
  const updateSport = useUpdateSport();
  const [closeTarget, setCloseTarget] = useState<CloseTarget | null>(null);
  const [courtSheet, setCourtSheet] = useState<CourtSheetMode | null>(null);
  const [sportSheet, setSportSheet] = useState<{ sport?: Sport } | null>(null);

  const list = sports.data ?? [];

  function openCourt(sport: Sport, venueId: number, name: string) {
    updateVenues.mutate([{ id: venueId, input: { is_active: true, maintenance_note: null } }], {
      onSuccess: () =>
        toast.show({ tone: 'success', message: `${sport.name} ${name} is open for bookings.` }),
    });
  }

  function openSport(sport: Sport) {
    updateSport.mutate(
      { id: sport.id, input: { is_active: true } },
      {
        onSuccess: () =>
          toast.show({ tone: 'success', message: `${sport.name} is open for bookings.` }),
      },
    );
  }

  const quickError = updateVenues.error ?? updateSport.error;

  return (
    <div>
      <PageHeader
        title="Courts & spots"
        subtitle="Add sports and courts, and open or close them. One booking takes a whole court."
        actions={
          list.length > 0 ? (
            <>
              <Button variant="ghost" leadingIcon={Plus} onClick={() => setSportSheet({})}>
                Add a sport
              </Button>
              <Button
                variant="secondary"
                leadingIcon={Plus}
                onClick={() => setCourtSheet({ kind: 'add' })}
              >
                Add a court
              </Button>
            </>
          ) : undefined
        }
      />

      {quickError ? (
        <Banner tone="danger" className="mb-5" text={getErrorMessage(quickError)} />
      ) : null}

      {sports.isPending ? (
        <div className="flex flex-col gap-3" aria-busy="true">
          <Skeleton className="h-48 rounded-xl" />
          <Skeleton className="h-32 rounded-xl" />
        </div>
      ) : sports.error ? (
        <Banner
          tone="danger"
          title="We couldn't load the courts"
          text={getErrorMessage(sports.error)}
          action={
            <Button size="sm" variant="secondary" onClick={() => void sports.refetch()}>
              Try again
            </Button>
          }
        />
      ) : list.length === 0 ? (
        <EmptyState
          icon={LandPlot}
          title="No sports yet"
          text="Add a sport, then add its courts or tables."
          action={
            <Button leadingIcon={Plus} onClick={() => setSportSheet({})}>
              Add a sport
            </Button>
          }
        />
      ) : (
        <div className="flex flex-col gap-8 lg:gap-6">
          {list.map((sport) => (
            <section
              key={sport.id}
              aria-labelledby={`sport-${sport.id}`}
              className="lg:overflow-hidden lg:rounded-xl lg:border lg:border-line lg:bg-white"
            >
              <header className="mb-3 flex flex-wrap items-center gap-x-3 gap-y-1 lg:mb-0 lg:bg-offwhite lg:px-5 lg:py-2">
                <h2 id={`sport-${sport.id}`} className="text-xl font-bold text-ink lg:text-lg">
                  {sport.name}{' '}
                  <span className="text-[0.9375rem] font-normal text-slate">
                    {sport.venues.length} {sport.venues.length === 1 ? 'court' : 'courts'}
                  </span>
                </h2>
                {!sport.is_active && <Tag>Closed to students</Tag>}
                <div className="ml-auto flex items-center gap-1">
                  <button
                    type="button"
                    onClick={() => setSportSheet({ sport })}
                    aria-label={`Edit ${sport.name}`}
                    className="inline-flex min-h-11 items-center gap-1.5 rounded-lg px-2 font-semibold text-au-red hover:bg-au-red-tint"
                  >
                    <Pencil aria-hidden="true" size={16} strokeWidth={2} />
                    Edit
                  </button>
                  <Toggle
                    checked={sport.is_active}
                    onChange={(open) =>
                      open
                        ? openSport(sport)
                        : setCloseTarget({
                            kind: 'sport',
                            id: sport.id,
                            name: sport.name,
                            courts: sport.venues.length,
                          })
                    }
                    label={`${sport.name} open for bookings`}
                    hideLabel
                    stateLabels={{ on: 'Open', off: 'Closed' }}
                  />
                </div>
              </header>
              {!sport.is_active && (
                <p className="mb-3 text-[0.9375rem] text-slate lg:mb-0 lg:px-5 lg:py-2">
                  Students can&apos;t book any {sport.name} court while the sport is closed.
                </p>
              )}
              {sport.venues.length === 0 ? (
                <p className="py-3 text-slate lg:px-5">No courts yet.</p>
              ) : (
                <ul className="flex flex-col gap-3 lg:gap-0">
                  {sport.venues.map((venue) => (
                    <CourtRow
                      key={venue.id}
                      venue={venue}
                      sportName={sport.name}
                      onToggleOpen={(open) =>
                        open
                          ? openCourt(sport, venue.id, venue.name)
                          : setCloseTarget({
                              kind: 'court',
                              id: venue.id,
                              name: `${sport.name} ${venue.name}`,
                            })
                      }
                      onEdit={() => setCourtSheet({ kind: 'edit', venue })}
                    />
                  ))}
                </ul>
              )}
              <div className="mt-2 lg:mt-0 lg:border-t lg:border-line lg:px-3 lg:py-1">
                <Button
                  variant="ghost"
                  size="sm"
                  leadingIcon={Plus}
                  onClick={() => setCourtSheet({ kind: 'add', sportId: sport.id })}
                >
                  Add a court to {sport.name}
                </Button>
              </div>
            </section>
          ))}
        </div>
      )}

      {closeTarget && (
        <CloseConfirmSheet target={closeTarget} onClose={() => setCloseTarget(null)} />
      )}
      {courtSheet && (
        <CourtSheet mode={courtSheet} sports={list} onClose={() => setCourtSheet(null)} />
      )}
      {sportSheet && (
        <SportSheet
          sport={sportSheet.sport}
          settings={settings}
          onClose={() => setSportSheet(null)}
        />
      )}
    </div>
  );
}
