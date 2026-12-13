import { fireEvent, screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { addDays } from '@/lib/time';
import { mockToday } from '@/mocks/clock';
import { resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { api } from '@/mocks/utils';
import { renderApp } from '@/test/app';

/* ID checks (AD03) attacks through the whole app: races with other staff and repeated shortcuts. */
beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => {
  server.resetHandlers();
  server.events.removeAllListeners();
});
afterAll(() => server.close());
beforeEach(() => {
  resetDb();
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: 1440 >= Number(/min-width:\s*(\d+)px/.exec(query)?.[1] ?? 0),
    media: query,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  }));
});

function track() {
  const patches: Request[] = [];
  const lists: string[] = [];
  server.events.on('request:start', ({ request }) => {
    const url = new URL(request.url);
    if (request.method === 'PATCH' && url.pathname.includes('/admin/users/')) patches.push(request);
    if (request.method === 'GET' && url.pathname.endsWith('/admin/users')) lists.push(url.search);
  });
  return { patches, lists };
}

async function openFirst() {
  const app = renderApp('/admin/verifications', { persona: 'reception_admin' });
  expect(await screen.findByRole('heading', { level: 2, name: 'Riya Shah' })).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText(/Access lasts until/), {
    target: { value: addDays(mockToday(), 180) },
  });
  (document.activeElement as HTMLElement | null)?.blur();
  return app;
}

describe('ID checks under attack', () => {
  it('another staff member acted first: says so in plain words and refreshes the list', async () => {
    server.use(
      http.patch(api('/admin/users/:id/status'), () =>
        HttpResponse.json(
          { error_code: 'INVALID_STATUS_TRANSITION', message: 'transition PENDING->APPROVED' },
          { status: 409 },
        ),
      ),
    );
    const { lists } = track();
    const { user } = await openFirst();
    const before = lists.length;
    await user.keyboard('a');
    expect(await screen.findByText('Someone else already checked this student.')).toBeVisible();
    await waitFor(() => expect(lists.length).toBeGreaterThan(before));
    expect(screen.queryByText(/PENDING->APPROVED/)).not.toBeInTheDocument();
  });

  it('pressing A twice quickly approves that student once (no second PATCH, no other student)', async () => {
    const { patches } = track();
    const { user } = await openFirst();
    await user.keyboard('aa');
    expect(await screen.findByText('Approved. Riya will get an email.')).toBeVisible();
    await screen.findByRole('heading', { level: 2, name: 'Meera Vora' });
    expect(patches).toHaveLength(1);
    expect(new URL(patches[0].url).pathname).toBe('/api/v1/admin/users/u-riya/status');
  });

  it('a View only user never reaches ID checks, even by URL', async () => {
    renderApp('/admin/verifications', { persona: 'view_only' });
    expect(await screen.findByText("You don't have access to this page")).toBeVisible();
    expect(screen.queryByText('Riya Shah')).not.toBeInTheDocument();
  });
});
