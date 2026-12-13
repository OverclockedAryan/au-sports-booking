import { Check, Plus } from 'lucide-react';
import { useRef, useState } from 'react';
import { Banner, Button, Input, Sheet, useToast } from '@/components/ui';
import { isApiError } from '@/lib/api/client';
import { getErrorMessage } from '@/lib/api/errors';
import type { Program } from '@/lib/api/types';
import { useCreateProgram, useUpdatePrograms } from './queries';

/** Add a programme (just a name, ADR-012) or rename one. */
export function ProgramSheet({ program, onClose }: { program?: Program; onClose: () => void }) {
  const toast = useToast();
  const [name, setName] = useState(program?.name ?? '');
  const [tried, setTried] = useState(false);
  const create = useCreateProgram();
  const update = useUpdatePrograms();
  const error = create.error ?? update.error;
  // Set from the first Save / Enter until the request settles. The form has no submit button of
  // its own, so the disabled footer button does not stop a second Enter, and a second POST of the
  // same name would come back as a duplicate after the first one was added.
  const saving = useRef(false);
  const duplicate = isApiError(error, 'DUPLICATE_RESOURCE');
  const nameError =
    tried && !name.trim()
      ? 'Give the programme a name.'
      : duplicate && error
        ? error.message
        : undefined;

  function save() {
    setTried(true);
    if (!name.trim() || saving.current) return;
    saving.current = true;
    const onSettled = () => {
      saving.current = false;
    };
    const onSuccess = () => {
      toast.show({
        tone: 'success',
        icon: Check,
        message: program
          ? `${name.trim()} saved.`
          : `${name.trim()} added. Students can pick it now.`,
      });
      onClose();
    };
    if (program) {
      update.mutate([{ id: program.id, input: { name: name.trim() } }], { onSuccess, onSettled });
    } else create.mutate({ name: name.trim() }, { onSuccess, onSettled });
  }

  return (
    <Sheet
      open
      onClose={onClose}
      title={program ? `Rename ${program.name}` : 'Add a programme'}
      footer={
        <>
          <Button
            leadingIcon={program ? Check : Plus}
            loading={create.isPending || update.isPending}
            onClick={save}
          >
            {program ? 'Save name' : 'Add programme'}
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
        <Input
          label="Programme name"
          value={name}
          maxLength={60}
          placeholder="For example: BDes"
          hint="Students pick this when they sign up."
          onChange={(e) => {
            create.reset();
            update.reset();
            setName(e.target.value);
          }}
          error={nameError}
          required
        />
        {error && !duplicate ? <Banner tone="danger" text={getErrorMessage(error)} /> : null}
      </form>
    </Sheet>
  );
}
