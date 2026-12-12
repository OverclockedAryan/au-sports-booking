import { Chip, Skeleton } from '@/components/ui';
import type { BookableSport } from '@/lib/api/types';

export interface SportChipsProps {
  sports: BookableSport[];
  selectedId: number | undefined;
  onSelect: (sportId: number) => void;
  loading?: boolean;
}

/** Sport picker (S05 / SD01). Scrolls sideways on phones, wraps on desktop. */
export function SportChips({ sports, selectedId, onSelect, loading }: SportChipsProps) {
  if (loading) {
    return (
      <div className="mb-4 flex gap-2" aria-hidden="true">
        {[0, 1, 2].map((index) => (
          <Skeleton key={index} className="h-11 w-28 rounded-full" />
        ))}
      </div>
    );
  }
  return (
    <div
      role="group"
      aria-label="Sport"
      className="-mx-4 mb-4 flex gap-2 overflow-x-auto px-4 pb-1 lg:mx-0 lg:flex-wrap lg:overflow-visible lg:px-0"
    >
      {sports.map((sport) => (
        <Chip key={sport.id} selected={sport.id === selectedId} onClick={() => onSelect(sport.id)}>
          {sport.name}
        </Chip>
      ))}
    </div>
  );
}
