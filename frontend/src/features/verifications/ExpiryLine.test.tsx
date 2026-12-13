import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { AdminStudent } from '@/lib/api/types';
import { formatShortDate } from '@/lib/time';
import { ExpiryLine, type ExpiryLineProps } from './ExpiryLine';

const STUDENT = {
  id: 'u-riya',
  proposed_verified_until: '2027-06-11',
  proposed_verified_until_source: 'validity_months',
} as AdminStudent;

function renderLine(props: Partial<ExpiryLineProps> = {}) {
  const onChange = vi.fn();
  const onEdit = vi.fn();
  const view = render(
    <ExpiryLine
      student={STUDENT}
      value={null}
      onChange={onChange}
      editing={false}
      onEdit={onEdit}
      minDate="2026-12-11"
      {...props}
    />,
  );
  const line = () => screen.getByText('If approved, access lasts until').parentElement!;
  return { ...view, onChange, onEdit, line };
}

describe('<ExpiryLine> (ADR-012: always a date, never "Not set yet")', () => {
  it('reads "If approved, access lasts until 11 Jun 2027 (6 months from today)" with Change', () => {
    const { line, onEdit } = renderLine();
    expect(line()).toHaveTextContent(
      `If approved, access lasts until${formatShortDate('2027-06-11')}(6 months from today)Change`,
    );
    expect(screen.queryByText(/Not set yet/)).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/Access lasts until/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Change' }));
    expect(onEdit).toHaveBeenCalledWith(true);
  });

  it('says "the usual renewal" until the server date is known', () => {
    const { line } = renderLine({ minDate: undefined });
    expect(line()).toHaveTextContent('(the usual renewal)');
  });

  it('opens a date field from today with the proposal, and reports a picked day', () => {
    const { onChange } = renderLine({ editing: true });
    const field = screen.getByLabelText(/Access lasts until/);
    expect(field).toHaveValue('2027-06-11');
    expect(field).toHaveAttribute('min', '2026-12-11');
    expect(screen.queryByRole('button', { name: 'Change' })).not.toBeInTheDocument();
    expect(
      screen.getByText(/Pick a different last day only if this student needs one\./),
    ).toBeInTheDocument();
    fireEvent.change(field, { target: { value: '2027-03-01' } });
    expect(onChange).toHaveBeenLastCalledWith('2027-03-01');
    // Clearing the field goes back to the usual date.
    fireEvent.change(field, { target: { value: '' } });
    expect(onChange).toHaveBeenLastCalledWith(null);
  });

  it('shows a picked day as "you picked this"', () => {
    const { line } = renderLine({ value: '2027-03-01', editing: true });
    expect(line()).toHaveTextContent(
      `If approved, access lasts until${formatShortDate('2027-03-01')}(you picked this)`,
    );
    expect(screen.getByLabelText(/Access lasts until/)).toHaveValue('2027-03-01');
  });

  it('shows the server error at the field', () => {
    renderLine({ editing: true, error: 'Pick an expiry date from today to 10 years ahead.' });
    expect(screen.getByText('Pick an expiry date from today to 10 years ahead.')).toBeVisible();
    expect(screen.getByLabelText(/Access lasts until/)).toHaveAttribute('aria-invalid', 'true');
  });
});
