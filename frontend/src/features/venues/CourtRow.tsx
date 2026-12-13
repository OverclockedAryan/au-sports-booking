import { LandPlot, Pencil, TriangleAlert, Users } from 'lucide-react';
import { Tag, Toggle } from '@/components/ui';
import type { Venue } from '@/lib/api/types';
import { cn } from '@/lib/cn';

export interface CourtRowProps {
  venue: Venue;
  sportName: string;
  onToggleOpen: (open: boolean) => void;
  onEdit: () => void;
}

/**
 * One court — a card on phones (AM11), a table row on desktop (AD07): how it is booked, the staff
 * note, Edit and Open / Closed. One grid, re-placed per breakpoint.
 *
 * Every court is a whole court for now (decision #61), so the Whole court / Shared spots choice and
 * the players-per-slot stepper are hidden (#152). A court that already has shared spots (only
 * sample data) shows its capacity read-only.
 */
export function CourtRow({ venue, sportName, onToggleOpen, onEdit }: CourtRowProps) {
  const label = `${sportName} ${venue.name}`;
  const shared = venue.capacity > 1;

  return (
    <li
      className={cn(
        'grid grid-cols-[minmax(0,1fr)_auto] items-center gap-3 rounded-xl border border-line bg-white p-4',
        'lg:grid-cols-[minmax(9rem,1fr)_minmax(15rem,1.5fr)_auto_auto] lg:gap-4 lg:rounded-none lg:border-0 lg:border-t lg:px-5 lg:py-3',
        !venue.is_active && 'bg-offwhite/60 lg:bg-offwhite/60',
      )}
    >
      <div className="col-start-1 row-start-1 flex min-w-0 flex-wrap items-center gap-2">
        <p className="text-lg font-semibold text-ink lg:text-base">{venue.name}</p>
        {venue.maintenance_note && (
          <Tag tone="amber" icon={TriangleAlert}>
            {venue.maintenance_note}
          </Tag>
        )}
      </div>

      <Toggle
        checked={venue.is_active}
        onChange={onToggleOpen}
        label={`${label} open for bookings`}
        hideLabel
        stateLabels={{ on: 'Open', off: 'Closed' }}
        className="col-start-2 row-start-1 lg:col-start-4"
      />

      <p className="col-span-2 row-start-2 flex min-h-12 items-center gap-2 text-slate lg:col-span-1 lg:col-start-2 lg:row-start-1">
        {shared ? (
          <>
            <Users aria-hidden="true" size={20} strokeWidth={2} />
            Shared spots · {venue.capacity} players per time slot
          </>
        ) : (
          <>
            <LandPlot aria-hidden="true" size={20} strokeWidth={2} />
            Whole court · 1 booking takes the court
          </>
        )}
      </p>

      <div className="col-span-2 row-start-3 lg:col-span-1 lg:col-start-3 lg:row-start-1">
        <button
          type="button"
          onClick={onEdit}
          aria-label={`Edit ${label}`}
          className="-ml-2 inline-flex min-h-11 items-center gap-1.5 rounded-lg px-2 font-semibold text-au-red hover:bg-au-red-tint lg:ml-0"
        >
          <Pencil aria-hidden="true" size={16} strokeWidth={2} />
          Edit
        </button>
      </div>
    </li>
  );
}
