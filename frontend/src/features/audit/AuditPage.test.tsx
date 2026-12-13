import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import type { AuditEntry } from '@/lib/api/types';
import { db, resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { api } from '@/mocks/utils';
import { renderApp } from '@/test/app';

beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => {
  server.resetHandlers();
  server.events.removeAllListeners();
});
afterAll(() => server.close());
beforeEach(() => resetDb());

function row(over: Partial<AuditEntry> = {}): AuditEntry {
  return {
    id: `a-${Math.random()}`,
    actor_id: 'u-sonia',
    actor_name: 'Sonia Mehta',
    action_type: 'VENUE_UPDATED',
    target_type: 'venue',
    target_id: '1',
    details: { before: { capacity: 2 }, after: { capacity: 4 } },
    created_at: '2026-12-11T13:05:00+05:30',
    summary: 'Sonia Mehta changed Court 1.',
    ...over,
  };
}

function auditRequests() {
  const urls: URL[] = [];
  server.events.on('request:start', ({ request }) => {
    const url = new URL(request.url);
    if (url.pathname.endsWith('/admin/audit-logs')) urls.push(url);
  });
  return urls;
}

const open = () => renderApp('/admin/audit', { persona: 'super_admin' });

describe('Activity log', () => {
  it('shows who did what and when, with before → after in words', async () => {
    db.audit = [
      row({ details: { before: { capacity: 2 }, after: { capacity: 4 }, reason: 'More players' } }),
    ];
    open();
    const list = await screen.findByRole('list', { name: 'Changes, newest first' });
    expect(within(list).getByText('Sonia Mehta changed Court 1.')).toBeVisible();
    expect(within(list).getByText('Today, 1:05 PM')).toBeVisible();
    expect(within(list).getByText(/Court changed/)).toBeVisible();
    expect(within(list).getByText('Players per time slot: 2 spots → 4 spots')).toBeVisible();
    expect(within(list).getByText('Reason: More players')).toBeVisible();
    expect(screen.getByText('Showing 1 of 1')).toBeInTheDocument();
  });

  it('shows a system action (no staff member, e.g. the expiry sweep) instead of crashing', async () => {
    db.audit = [
      row({
        actor_id: null,
        actor_name: null,
        action_type: 'VERIFICATION_EXPIRED_SWEEP',
        summary: 'Access ended for 3 students.',
        details: {},
      }),
    ];
    open();
    expect(await screen.findByText('Access ended for 3 students.')).toBeVisible();
    expect(screen.getByText(/Verification expired sweep/)).toBeVisible();
    expect(screen.queryByText('Something went wrong')).not.toBeInTheDocument();
  });

  it('filters by person, change and dates, and offers to clear when nothing matches', async () => {
    const urls = auditRequests();
    const { user } = open();
    await screen.findByRole('list', { name: 'Changes, newest first' });
    await user.selectOptions(screen.getByRole('combobox', { name: 'What' }), 'STAFF_REMOVED');
    await user.type(screen.getByLabelText('From'), '2030-01-01');
    expect(await screen.findByText('Nothing matches these filters')).toBeVisible();
    const last = urls.at(-1)!;
    expect(last.searchParams.get('action_type')).toBe('STAFF_REMOVED');
    expect(last.searchParams.get('from_date')).toBe('2030-01-01');
    await user.click(screen.getByRole('button', { name: 'Clear filters' }));
    expect(await screen.findByRole('list', { name: 'Changes, newest first' })).toBeVisible();
    expect(screen.getByRole('combobox', { name: 'What' })).toHaveValue('');
    expect(screen.getByLabelText('From')).toHaveValue('');
  });

  it('says "No changes yet" on an empty log, without a clear button', async () => {
    db.audit = [];
    open();
    expect(await screen.findByText('No changes yet')).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Clear filters' })).not.toBeInTheDocument();
  });

  it('pages through a long log 25 at a time', async () => {
    db.audit = Array.from({ length: 60 }, (_, i) =>
      row({
        id: `a-${i}`,
        summary: `Change number ${i}`,
        created_at: `2026-12-11T${String(10 + (i % 4)).padStart(2, '0')}:00:00+05:30`,
      }),
    );
    const { user } = open();
    expect(await screen.findByText('Showing 25 of 60')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Show more' }));
    expect(await screen.findByText('Showing 50 of 60')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Show more' }));
    expect(await screen.findByText('Showing 60 of 60')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Show more' })).not.toBeInTheDocument();
  });

  it('renders long, RTL and emoji names and summaries as plain text (no HTML)', async () => {
    const long = 'Z'.repeat(300);
    db.audit = [
      row({ actor_name: 'زينب خان 🏸', summary: '<img src=x onerror=alert(1)> renamed a court' }),
      row({ actor_name: long, summary: long }),
    ];
    open();
    expect(await screen.findByText('<img src=x onerror=alert(1)> renamed a court')).toBeVisible();
    expect(document.querySelector('img[src="x"]')).toBeNull();
    expect(screen.getAllByText(long).length).toBeGreaterThan(0);
  });

  it('keeps the page with a retry when the log fails to load', async () => {
    server.use(http.get(api('/admin/audit-logs'), () => HttpResponse.error()));
    const { user } = open();
    expect(await screen.findByText("We couldn't load the activity log")).toBeVisible();
    server.resetHandlers();
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    await waitFor(() =>
      expect(screen.getByRole('list', { name: 'Changes, newest first' })).toBeVisible(),
    );
  });
});
