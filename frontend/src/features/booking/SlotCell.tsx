import { useCallback, useContext, useId } from 'react';
import { SlotButton } from '@/components/ui';
import type { CourtSlots, Slot } from '@/lib/api/types';
import { cn } from '@/lib/cn';
import { formatTime } from '@/lib/time';
import { SlotsReadOnlyContext } from './slotsReadOnly';

export interface SlotCellProps {
  court: CourtSlots;
  slot: Slot;
  /** The confirm sheet is open for this slot. */
  selected: boolean;
  /** Opened from an Invite friends link: ring + scrolled into view. */
  highlighted: boolean;
  onPick: (court: CourtSlots, slot: Slot) => void;
}

function prefersReducedMotion() {
  return (
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches
  );
}

/** One slot (SlotButton) with the deep-link highlight. Used by court cards and the board. */
export function SlotCell({ court, slot, selected, highlighted, onPick }: SlotCellProps) {
  const noteId = useId();
  const readOnly = useContext(SlotsReadOnlyContext);
  // Scroll the linked slot into view and focus it (never books anything). Disabled slots
  // (full, closed) can't take focus; the notice above the grid explains them.
  const reveal = useCallback((element: HTMLDivElement | null) => {
    if (!element) return;
    element.scrollIntoView?.({
      block: 'center',
      inline: 'nearest',
      behavior: prefersReducedMotion() ? 'auto' : 'smooth',
    });
    element.querySelector('button')?.focus({ preventScroll: true });
  }, []);

  return (
    <div
      ref={highlighted ? reveal : undefined}
      data-highlighted={highlighted || undefined}
      className={cn(
        'rounded-lg',
        highlighted && 'ring-4 ring-gold ring-offset-2 ring-offset-white',
      )}
    >
      <SlotButton
        state={slot.state}
        selected={selected}
        time={formatTime(slot.start)}
        capacity={slot.capacity}
        spotsLeft={slot.spots_left}
        blockReason={slot.block_reason}
        contextLabel={court.name}
        aria-describedby={highlighted ? noteId : undefined}
        {...(readOnly ? { disabled: true } : {})}
        onClick={() => onPick(court, slot)}
      />
      {highlighted && (
        <span id={noteId} className="sr-only">
          Your friend&apos;s game
        </span>
      )}
    </div>
  );
}
