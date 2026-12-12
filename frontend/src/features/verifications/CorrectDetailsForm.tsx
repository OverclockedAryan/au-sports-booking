import { useState } from 'react';
import { Banner, Button, Select, useToast } from '@/components/ui';
import { getErrorMessage } from '@/lib/api/errors';
import { usePrograms } from '@/lib/api/queries';
import type { AdminStudent } from '@/lib/api/types';
import { useUpdateVerification } from './queries';
import { admissionYears, studentName } from './verificationModel';

export interface CorrectDetailsFormProps {
  student: AdminStudent;
  thisYear: number;
  onDone: () => void;
}

/** Correct the programme / admission year the student picked (PATCH /admin/users/{id}/verification). */
export function CorrectDetailsForm({ student, thisYear, onDone }: CorrectDetailsFormProps) {
  const toast = useToast();
  const { data: programs = [] } = usePrograms();
  const update = useUpdateVerification();
  const [programId, setProgramId] = useState(String(student.program?.id ?? ''));
  const [year, setYear] = useState(String(student.admission_year ?? ''));
  const [error, setError] = useState<string | null>(null);

  const options = programs.map((p) => ({ value: String(p.id), label: p.name }));
  if (student.program && !programs.some((p) => p.id === student.program?.id)) {
    options.unshift({ value: String(student.program.id), label: student.program.name });
  }

  async function save() {
    setError(null);
    try {
      await update.mutateAsync({
        userId: student.id,
        input: { program_id: Number(programId), admission_year: Number(year) },
      });
      toast.show({ message: `${studentName(student)}'s details were updated.`, tone: 'success' });
      onDone();
    } catch (e) {
      setError(getErrorMessage(e));
    }
  }

  return (
    <div className="flex flex-col gap-3 rounded-xl border border-line bg-white p-4">
      <p className="font-semibold text-ink">Correct programme or year</p>
      {error && <Banner tone="danger" text={error} />}
      <div className="grid gap-3 sm:grid-cols-2">
        <Select
          label="Programme"
          options={options}
          value={programId}
          onChange={(event) => setProgramId(event.target.value)}
        />
        <Select
          label="Admission year"
          options={admissionYears(thisYear).map((y) => ({ value: String(y), label: String(y) }))}
          value={year}
          onChange={(event) => setYear(event.target.value)}
        />
      </div>
      <div className="flex flex-wrap gap-2">
        <Button size="sm" loading={update.isPending} onClick={() => void save()}>
          Save details
        </Button>
        <Button size="sm" variant="secondary" onClick={onDone}>
          Cancel
        </Button>
      </div>
    </div>
  );
}
