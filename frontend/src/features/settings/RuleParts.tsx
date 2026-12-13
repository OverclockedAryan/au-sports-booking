import { ChevronDown, CircleAlert } from 'lucide-react';
import { type ReactNode } from 'react';
import { cn } from '@/lib/cn';

const pill =
  'min-h-11 rounded-lg border bg-white font-bold text-ink hover:border-slate ' +
  'aria-invalid:border-2 aria-invalid:border-danger';

export interface PillOption {
  value: string;
  label: string;
}

/** `<ValuePill>`: the value inside a rule sentence, as a native select. */
export function PillSelect({
  label,
  value,
  options,
  onChange,
  changed = false,
}: {
  /** Accessible name — the sentence the pill sits in. */
  label: string;
  value: string;
  options: readonly PillOption[];
  onChange: (value: string) => void;
  changed?: boolean;
}) {
  return (
    <span className="relative inline-flex">
      <select
        aria-label={label}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className={cn(
          pill,
          'appearance-none border-line-strong py-1.5 pr-9 pl-3',
          changed && 'ring-2 ring-gold ring-offset-1',
        )}
      >
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
      <ChevronDown
        aria-hidden="true"
        size={18}
        strokeWidth={2}
        className="pointer-events-none absolute top-1/2 right-3 -translate-y-1/2 text-slate"
      />
    </span>
  );
}

/** A time value inside a rule sentence ("Courts are open from [8:00 AM]"). */
export function PillTime({
  label,
  value,
  onChange,
  invalid,
  changed,
  step = 900,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  invalid?: boolean;
  changed?: boolean;
  step?: number;
}) {
  return (
    <input
      type="time"
      aria-label={label}
      aria-invalid={invalid || undefined}
      value={value}
      step={step}
      onChange={(e) => onChange(e.target.value)}
      className={cn(
        pill,
        'border-line-strong px-3 py-1.5',
        changed && 'ring-2 ring-gold ring-offset-1',
      )}
    />
  );
}

/** One rule as a sentence: words and pills flow together; help text and errors below. */
export function RuleSentence({
  children,
  help,
  error,
}: {
  children: ReactNode;
  help?: ReactNode;
  error?: string;
}) {
  return (
    <div className="border-t border-line py-4 first:border-t-0 first:pt-1">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-2 text-[1.0625rem] text-ink">
        {children}
      </div>
      {error && (
        <p className="mt-2 flex items-center gap-1.5 text-[0.9375rem] font-semibold text-danger">
          <CircleAlert aria-hidden="true" size={16} strokeWidth={2} />
          {error}
        </p>
      )}
      {help && <p className="mt-1.5 text-[0.9375rem] text-slate">{help}</p>}
    </div>
  );
}
