import {
  Ban,
  CalendarX2,
  Check,
  CirclePlus,
  Eye,
  Info,
  Radio,
  Undo2,
  UserX,
  Users,
  X,
} from 'lucide-react';
import { useState, type ReactNode } from 'react';
import { VIEW_ONLY_SENTENCE } from '@/auth/roles';
import { useSession } from '@/auth/useSession';
import { Avatar, Button, IconButton, SpotsMeter, Tag } from '@/components/ui';
import type { RosterCourt, RosterPlayer, RosterSlot } from '@/lib/api/types';
import { cn } from '@/lib/cn';
import { formatTime } from '@/lib/time';
import {
  courtLabel,
  isPast,
  isRunning,
  noShowAllowed,
  playerMeta,
  playersLabel,
  slotTimeLine,
} from './boardModel';
import { CancelBookingSheet } from './CancelBookingSheet';
import { type RosterActions } from './useRosterActions';

export interface RosterViewProps {
  court: RosterCourt;
  slot: RosterSlot;
  nowMs: number;
  /** MANAGE_BOOKINGS — View only gets read-only tags and no buttons at all. */
  canManage: boolean;
  actions: RosterActions;
}

/** The slot's time line with a live icon while the game is on ("4:00 – 5:00 PM · started 5 min ago"). */
export function RosterTimeLine({ slot, nowMs }: { slot: RosterSlot; nowMs: number }) {
  return (
    <span className="flex items-center gap-2 text-[0.9375rem] text-slate">
      {isRunning(slot, nowMs) && (
        <Radio aria-hidden="true" size={18} strokeWidth={2} className="shrink-0 text-au-red" />
      )}
      {slotTimeLine(slot, nowMs)}
    </span>
  );
}

/** Desktop side panel (AD02, AD11): header with close button + the roster. */
export function RosterPanel({ onClose, ...props }: RosterViewProps & { onClose: () => void }) {
  return (
    <section
      aria-labelledby="roster-panel-title"
      className="rounded-xl border border-line bg-white p-5 shadow-sm"
    >
      <div className="flex items-start gap-2">
        <h2 id="roster-panel-title" className="min-w-0 flex-1 pt-1.5 text-xl font-bold text-ink">
          {courtLabel(props.court)}
        </h2>
        <IconButton icon={X} label="Close roster" onClick={onClose} className="-mt-1 -mr-2" />
      </div>
      <div className="mt-1 mb-4">
        <RosterTimeLine slot={props.slot} nowMs={props.nowMs} />
      </div>
      <RosterView {...props} />
    </section>
  );
}

/**
 * Who's playing (AD02, AD11, AM03): players with programme · year and status, a No-show button
 * per player once allowed (Undo toast after), "N spots free", and the quieter "Cancel a booking…".
 */
export function RosterView({ court, slot, nowMs, canManage, actions }: RosterViewProps) {
  const { me } = useSession();
  const [cancelOpen, setCancelOpen] = useState(false);
  const closed = Boolean(slot.block_reason);
  const ended = isPast(slot, nowMs);
  const cancellable = slot.players.filter((p) => p.status === 'CONFIRMED');
  const noShowAfter = me?.settings.no_show_after_mins ?? 10;

  return (
    <div className="flex flex-col gap-3">
      {closed ? (
        <p className="flex items-start gap-3 rounded-xl border border-dashed border-blocked-line bg-blocked px-4 py-3 text-ink">
          <Ban
            aria-hidden="true"
            size={20}
            strokeWidth={2}
            className="mt-0.5 shrink-0 text-slate"
          />
          <span>
            <span className="font-semibold">Closed · {slot.block_reason}.</span> Students can&apos;t
            book this time.
          </span>
        </p>
      ) : (
        <p className="flex items-center gap-3 rounded-xl bg-offwhite px-4 py-3 font-semibold text-ink">
          <Users aria-hidden="true" size={20} strokeWidth={2} className="shrink-0 text-slate" />
          <span className="flex-1">{playersLabel(slot.booked_count, slot.capacity)} booked</span>
          <SpotsMeter
            capacity={slot.capacity}
            taken={slot.booked_count}
            decorative
            className="text-charcoal"
          />
        </p>
      )}

      {slot.players.length > 0 ? (
        <ul aria-label="Players" className="flex flex-col gap-2">
          {slot.players.map((player) => (
            <PlayerRow
              key={player.booking_id}
              player={player}
              slot={slot}
              nowMs={nowMs}
              canManage={canManage}
              actions={actions}
            />
          ))}
        </ul>
      ) : (
        !closed && <p className="px-1 text-slate">No one has booked this time yet.</p>
      )}

      {!closed && slot.spots_left > 0 && (
        <p className="flex items-center gap-3 rounded-xl border border-dashed border-line-strong px-4 py-3 text-[0.9375rem] text-charcoal">
          <CirclePlus
            aria-hidden="true"
            size={20}
            strokeWidth={2}
            className="shrink-0 text-green"
          />
          {/* Note: "can still book" still uses end > now. walk_in_cutoff_mins is now in GET /me
              settings; applying it here (and wording the last minutes before the end) is still to do. */}
          {slot.spots_left} spot{slot.spots_left === 1 ? '' : 's'} free
          {ended ? ' — not used' : ' — students can still book'}
        </p>
      )}

      {canManage ? (
        <>
          {slot.players.length > 0 && (
            <p className="flex items-start gap-2 px-1 text-sm text-slate">
              <Info aria-hidden="true" size={16} strokeWidth={2} className="mt-0.5 shrink-0" />
              &ldquo;No-show&rdquo; works from {noShowAfter} minutes after the start. It frees the
              spot for someone else and can be undone while the game is on.
            </p>
          )}
          {!ended && cancellable.length > 0 && (
            <div className="flex justify-center pt-1">
              <Button variant="ghost" leadingIcon={CalendarX2} onClick={() => setCancelOpen(true)}>
                Cancel a booking…
              </Button>
            </div>
          )}
        </>
      ) : (
        <p className="flex items-start gap-3 rounded-xl bg-gold-tint px-4 py-3 text-[0.9375rem] text-ink">
          <Eye
            aria-hidden="true"
            size={20}
            strokeWidth={2}
            className="mt-0.5 shrink-0 text-gold-dark"
          />
          {VIEW_ONLY_SENTENCE}
        </p>
      )}

      {cancelOpen && (
        <CancelBookingSheet
          court={court}
          slot={slot}
          players={cancellable}
          onCancel={actions.cancelBooking}
          onClose={() => setCancelOpen(false)}
        />
      )}
    </div>
  );
}

interface PlayerRowProps {
  player: RosterPlayer;
  slot: RosterSlot;
  nowMs: number;
  canManage: boolean;
  actions: RosterActions;
}

function PlayerRow({ player, slot, nowMs, canManage, actions }: PlayerRowProps) {
  const noShow = player.status === 'NO_SHOW';
  const pending = actions.pendingBookingId === player.booking_id;
  const undoRefused = actions.undoRefused.has(player.booking_id);

  let trailing: ReactNode;
  if (!canManage) {
    trailing = noShow ? (
      <Tag tone="danger" icon={UserX}>
        No-show
      </Tag>
    ) : (
      <Tag tone="green" icon={Check}>
        Booked
      </Tag>
    );
  } else if (noShow) {
    trailing = (
      <span className="flex flex-wrap items-center justify-end gap-x-1">
        <span className="flex items-center gap-1 text-[0.9375rem] font-semibold text-danger">
          <UserX aria-hidden="true" size={18} strokeWidth={2} />
          No-show
        </span>
        {undoRefused ? (
          <span className="text-sm text-slate">Spot taken</span>
        ) : (
          !isPast(slot, nowMs) && (
            <Button
              variant="ghost"
              size="sm"
              leadingIcon={Undo2}
              loading={pending}
              aria-label={`Undo no-show, ${player.full_name}`}
              onClick={() => void actions.undoNoShow(player)}
            >
              Undo
            </Button>
          )
        )}
      </span>
    );
  } else if (noShowAllowed(slot, nowMs)) {
    trailing = (
      <Button
        variant="secondary"
        size="sm"
        leadingIcon={UserX}
        loading={pending}
        aria-label={`No-show, ${player.full_name}`}
        onClick={() => void actions.markNoShow(player, slot)}
      >
        No-show
      </Button>
    );
  } else {
    trailing = (
      <span className="text-right text-sm text-slate">
        No-show from {formatTime(slot.no_show_allowed_from)}
      </span>
    );
  }

  return (
    <li
      className={cn(
        'flex items-center gap-3 rounded-xl border px-3 py-2.5',
        noShow ? 'border-danger/20 bg-danger-tint' : 'border-line bg-white',
      )}
    >
      <Avatar name={player.full_name} tone="gold" />
      <span className="min-w-0 flex-1">
        <span className="block font-semibold break-words text-ink">{player.full_name}</span>
        <span className="block text-sm text-slate">{playerMeta(player)}</span>
      </span>
      <span className="shrink-0">{trailing}</span>
    </li>
  );
}
