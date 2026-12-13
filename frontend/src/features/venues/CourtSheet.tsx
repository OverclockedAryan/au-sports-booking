import { Check, LandPlot, Plus } from 'lucide-react';
import { useState } from 'react';
import { Banner, Button, Input, Select, Sheet, useToast } from '@/components/ui';
import { isApiError } from '@/lib/api/client';
import { getErrorMessage } from '@/lib/api/errors';
import type { Sport, Venue } from '@/lib/api/types';
import { useCreateVenue, useUpdateVenues } from './queries';

export type CourtSheetMode = { kind: 'add'; sportId?: number } | { kind: 'edit'; venue: Venue };

/**
 * Add a court (sport and name) or rename one and set its staff note. Every court is a whole court
 * for now (decision #61): a new court is created without a capacity, so it gets 1 (#152).
 */
export function CourtSheet({
  mode,
  sports,
  onClose,
}: {
  mode: CourtSheetMode;
  sports: Sport[];
  onClose: () => void;
}) {
  const toast = useToast();
  const editing = mode.kind === 'edit' ? mode.venue : null;
  const [sportId, setSportId] = useState<string>(
    String(
      editing?.sport_id ?? (mode.kind === 'add' ? mode.sportId : undefined) ?? sports[0]?.id ?? '',
    ),
  );
  const [name, setName] = useState(editing?.name ?? '');
  const [note, setNote] = useState(editing?.maintenance_note ?? '');
  const [tried, setTried] = useState(false);
  const create = useCreateVenue();
  const update = useUpdateVenues();
  const error = create.error ?? update.error;
  const duplicate = isApiError(error, 'DUPLICATE_RESOURCE');
  const nameError =
    tried && !name.trim()
      ? 'Give the court a name.'
      : duplicate && error
        ? error.message
        : undefined;
  const sportName = sports.find((s) => String(s.id) === sportId)?.name ?? '';

  function save() {
    setTried(true);
    if (!name.trim() || !sportId) return;
    if (editing) {
      update.mutate(
        [{ id: editing.id, input: { name: name.trim(), maintenance_note: note.trim() || null } }],
        {
          onSuccess: () => {
            toast.show({
              tone: 'success',
              icon: Check,
              message: `${sportName} ${name.trim()} saved.`,
            });
            onClose();
          },
        },
      );
    } else {
      create.mutate(
        { sport_id: Number(sportId), name: name.trim(), is_active: true },
        {
          onSuccess: () => {
            toast.show({
              tone: 'success',
              icon: Check,
              message: `${sportName} ${name.trim()} added. Students can book it now.`,
            });
            onClose();
          },
        },
      );
    }
  }

  return (
    <Sheet
      open
      onClose={onClose}
      title={editing ? `Edit ${sportName} ${editing.name}` : 'Add a court'}
      footer={
        <>
          <Button
            leadingIcon={editing ? Check : Plus}
            loading={create.isPending || update.isPending}
            onClick={save}
          >
            {editing ? 'Save court' : 'Add court'}
          </Button>
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
        </>
      }
    >
      <form
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          save();
        }}
        className="flex flex-col gap-5"
      >
        {!editing && (
          <Select
            label="Sport"
            value={sportId}
            onChange={(e) => {
              create.reset();
              setSportId(e.target.value);
            }}
            // A court can't be added under an inactive sport (409 SPORT_INACTIVE).
            options={sports.map((s) => ({
              value: String(s.id),
              label: s.is_active ? s.name : `${s.name} (inactive)`,
            }))}
          />
        )}
        <Input
          label="Court name"
          value={name}
          maxLength={40}
          placeholder="For example: Court 5 or Table 3"
          onChange={(e) => {
            create.reset();
            update.reset();
            setName(e.target.value);
          }}
          error={nameError}
          required
        />
        {!editing && (
          <p className="flex items-center gap-2 text-[0.9375rem] text-slate">
            <LandPlot aria-hidden="true" size={20} strokeWidth={2} className="shrink-0" />
            Whole court: one booking takes the whole court.
          </p>
        )}
        {editing && (
          <Input
            label="Note for staff"
            required={false}
            value={note}
            maxLength={60}
            placeholder="For example: Net repair"
            hint="Shown next to the court on this page. Students don't see it."
            onChange={(e) => setNote(e.target.value)}
          />
        )}
        {error && !duplicate ? <Banner tone="danger" text={getErrorMessage(error)} /> : null}
      </form>
    </Sheet>
  );
}
