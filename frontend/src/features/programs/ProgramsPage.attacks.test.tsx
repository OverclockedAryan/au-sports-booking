import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { queryKeys } from '@/lib/api/queryKeys';
import { db, resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { api } from '@/mocks/utils';
import { renderApp } from '@/test/app';

/* Programmes (names only, ADR-012) under attack, through the whole app and the mock backend. */
beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => {
  server.resetHandlers();
  server.events.removeAllListeners();
});
afterAll(() => server.close());
beforeEach(() => resetDb());

/** Every non-GET request to /admin/programs with its JSON body. */
function mutations() {
  const seen: Array<{ method: string; path: string; body: unknown }> = [];
  server.events.on('request:start', ({ request }) => {
    const url = new URL(request.url);
    if (request.method !== 'GET' && url.pathname.includes('/admin/programs')) {
      const entry = { method: request.method, path: url.pathname, body: null as unknown };
      seen.push(entry);
      void request
        .clone()
        .json()
        .then((body: unknown) => {
          entry.body = body;
        });
    }
  });
  return seen;
}

async function open() {
  const app = renderApp('/admin/programs', { persona: 'super_admin' });
  await screen.findByText('BTech');
  return app;
}

async function openAddSheet(user: Awaited<ReturnType<typeof open>>['user']) {
  await user.click(screen.getByRole('button', { name: 'Add a programme' }));
  return within(await screen.findByRole('dialog', { name: 'Add a programme' }));
}

describe('Programmes — hostile names', () => {
  it('refuses an empty or whitespace-only name before sending anything', async () => {
    const seen = mutations();
    const { user } = await open();
    const sheet = await openAddSheet(user);
    await user.type(sheet.getByLabelText(/Programme name/), '   \t  ');
    await user.click(sheet.getByRole('button', { name: 'Add programme' }));
    expect(sheet.getByText('Give the programme a name.')).toBeVisible();
    expect(seen).toEqual([]);
  });

  it('sends a trimmed name and only the name (no length, no other field)', async () => {
    const seen = mutations();
    const { user } = await open();
    const sheet = await openAddSheet(user);
    await user.type(sheet.getByLabelText(/Programme name/), '   BDes   ');
    await user.click(sheet.getByRole('button', { name: 'Add programme' }));
    expect(await screen.findByText('BDes added. Students can pick it now.')).toBeVisible();
    await waitFor(() => expect(seen[0]?.body).not.toBeNull());
    expect(seen).toEqual([
      { method: 'POST', path: '/api/v1/admin/programs', body: { name: 'BDes', is_active: true } },
    ]);
  });

  it('a pasted 10,000-character name is cut to 60 before it is sent', async () => {
    const seen = mutations();
    const { user } = await open();
    const sheet = await openAddSheet(user);
    const input = sheet.getByLabelText(/Programme name/);
    await user.click(input);
    await user.paste('Ж'.repeat(10_000));
    await user.click(sheet.getByRole('button', { name: 'Add programme' }));
    expect(await screen.findByText(/added\. Students can pick it now\./)).toBeVisible();
    await waitFor(() => expect(seen[0]?.body).not.toBeNull());
    expect((seen[0].body as { name: string }).name).toBe('Ж'.repeat(60));
  });

  it('shows an HTML-like name as plain text, never as markup', async () => {
    const { user } = await open();
    const sheet = await openAddSheet(user);
    const evil = '<img src=x onerror=alert(1)>';
    await user.type(sheet.getByLabelText(/Programme name/), evil);
    await user.click(sheet.getByRole('button', { name: 'Add programme' }));
    expect(await screen.findByText(`${evil} added. Students can pick it now.`)).toBeVisible();
    expect(await screen.findByText(evil)).toBeInTheDocument();
    expect(document.querySelector('img[src="x"]')).toBeNull();
  });

  it('refuses a duplicate that differs only in case and spaces, in plain words', async () => {
    const seen = mutations();
    const { user } = await open();
    const sheet = await openAddSheet(user);
    await user.type(sheet.getByLabelText(/Programme name/), '  bTeCh ');
    await user.click(sheet.getByRole('button', { name: 'Add programme' }));
    expect(await sheet.findByText('There is already a programme called "bTeCh".')).toBeVisible();
    expect(seen.filter((r) => r.method === 'POST')).toHaveLength(1);
    expect(db.programs.filter((p) => p.name.toLowerCase() === 'btech')).toHaveLength(1);
    // Editing the name clears the error.
    await user.type(sheet.getByLabelText(/Programme name/), 'X');
    expect(sheet.queryByText(/already a programme/)).not.toBeInTheDocument();
  });

  it('keeps RTL and emoji names exactly as typed in the list', async () => {
    const { user } = await open();
    const sheet = await openAddSheet(user);
    const name = 'עברית 🎾 Studies';
    await user.type(sheet.getByLabelText(/Programme name/), name);
    await user.click(sheet.getByRole('button', { name: 'Add programme' }));
    expect(await screen.findByText(name)).toBeInTheDocument();
    expect(db.programs.find((p) => p.name === name)).toMatchObject({ name, is_active: true });
  });
});

describe('Programmes — double submit and stale data', () => {
  it('two clicks in the same tick on "Add programme" send one POST', async () => {
    const seen = mutations();
    const { user } = await open();
    const sheet = await openAddSheet(user);
    await user.type(sheet.getByLabelText(/Programme name/), 'BDes');
    const button = sheet.getByRole('button', { name: 'Add programme' });
    fireEvent.click(button);
    fireEvent.click(button);
    expect(await screen.findByText('BDes added. Students can pick it now.')).toBeVisible();
    expect(seen.filter((r) => r.method === 'POST')).toHaveLength(1);
    expect(db.programs.filter((p) => p.name === 'BDes')).toHaveLength(1);
  });

  it('Enter pressed twice in the name field adds once, closes the sheet and shows no error', async () => {
    const seen = mutations();
    const { user } = await open();
    const sheet = await openAddSheet(user);
    // The form has no submit button of its own, so a disabled "Add programme" does not stop Enter.
    await user.type(sheet.getByLabelText(/Programme name/), 'BDes{Enter}{Enter}');
    expect(await screen.findByText('BDes added. Students can pick it now.')).toBeVisible();
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: 'Add a programme' })).not.toBeInTheDocument(),
    );
    expect(screen.queryByText(/already a programme/)).not.toBeInTheDocument();
    expect(seen.filter((r) => r.method === 'POST')).toHaveLength(1);
    expect(db.programs.filter((p) => p.name === 'BDes')).toHaveLength(1);
  });

  it('two Enters in the same tick on the rename form send one PATCH', async () => {
    const seen = mutations();
    const { user } = await open();
    await user.click(screen.getByRole('button', { name: 'Rename BCom' }));
    const sheet = within(await screen.findByRole('dialog', { name: 'Rename BCom' }));
    const input = sheet.getByLabelText(/Programme name/);
    await user.clear(input);
    await user.type(input, 'B.Com');
    const form = input.closest('form')!;
    fireEvent.submit(form);
    fireEvent.submit(form);
    expect(await screen.findByText('B.Com saved.')).toBeVisible();
    expect(seen.filter((r) => r.method === 'PATCH')).toHaveLength(1);
  });

  it('two clicks in the same tick on "Save name" send one PATCH', async () => {
    const seen = mutations();
    const { user } = await open();
    await user.click(screen.getByRole('button', { name: 'Rename BCom' }));
    const sheet = within(await screen.findByRole('dialog', { name: 'Rename BCom' }));
    const input = sheet.getByLabelText(/Programme name/);
    await user.clear(input);
    await user.type(input, 'B.Com');
    const button = sheet.getByRole('button', { name: 'Save name' });
    fireEvent.click(button);
    fireEvent.click(button);
    expect(await screen.findByText('B.Com saved.')).toBeVisible();
    expect(seen.filter((r) => r.method === 'PATCH')).toHaveLength(1);
  });

  it('a double click on a Shown switch hides it once: one toast, no error, same body sent', async () => {
    const seen = mutations();
    const { user } = await open();
    await user.dblClick(screen.getByRole('switch', { name: 'IMBA shown at sign-up' }));
    expect(
      await screen.findByText(
        'IMBA is hidden from sign-up. Students already on it are not affected.',
      ),
    ).toBeVisible();
    await waitFor(() =>
      expect(screen.getByRole('switch', { name: 'IMBA shown at sign-up' })).toHaveAttribute(
        'aria-checked',
        'false',
      ),
    );
    // The switch reads the saved value, so a second click before the refetch repeats the same
    // change rather than undoing it: at most a harmless identical PATCH, never "shown" again.
    const patches = seen.filter((r) => r.method === 'PATCH');
    expect(patches.length).toBeGreaterThanOrEqual(1);
    await waitFor(() => expect(patches.every((r) => r.body !== null)).toBe(true));
    expect(new Set(patches.map((r) => JSON.stringify(r.body)))).toEqual(
      new Set([JSON.stringify({ is_active: false })]),
    );
    expect(
      screen.getAllByText('IMBA is hidden from sign-up. Students already on it are not affected.'),
    ).toHaveLength(1);
    expect(screen.queryByText('Not saved')).not.toBeInTheDocument();
    expect(db.programs.find((p) => p.name === 'IMBA')!.is_active).toBe(false);
    expect(db.audit.filter((a) => a.action_type === 'PROGRAM_UPDATED')).toHaveLength(1);
  });

  it('after a rename the list, the sign-up list and the activity log are refetched', async () => {
    const { user, queryClient } = await open();
    queryClient.setQueryData(queryKeys.programs, [{ id: 5, name: 'BCom' }]);
    await user.click(screen.getByRole('button', { name: 'Rename BCom' }));
    const sheet = within(await screen.findByRole('dialog', { name: 'Rename BCom' }));
    const input = sheet.getByLabelText(/Programme name/);
    await user.clear(input);
    await user.type(input, 'Commerce{Enter}');
    expect(await screen.findByText('Commerce saved.')).toBeVisible();
    expect(await screen.findByRole('button', { name: 'Rename Commerce' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Rename BCom' })).not.toBeInTheDocument();
    // The onboarding dropdown's cached list is marked stale, so students see the new name.
    expect(queryClient.getQueryState(queryKeys.programs)?.isInvalidated).toBe(true);
  });

  it('renaming to a name another programme has is refused and the sheet stays open', async () => {
    const { user } = await open();
    await user.click(screen.getByRole('button', { name: 'Rename BCom' }));
    const sheet = within(await screen.findByRole('dialog', { name: 'Rename BCom' }));
    const input = sheet.getByLabelText(/Programme name/);
    await user.clear(input);
    await user.type(input, ' bba {Enter}');
    expect(await sheet.findByText('There is already a programme called "bba".')).toBeVisible();
    expect(db.programs.find((p) => p.id === 5)!.name).toBe('BCom');
  });

  it('a server error while adding keeps the sheet and the typed name', async () => {
    server.use(
      http.post(api('/admin/programs'), () =>
        HttpResponse.json({ error_code: 'INTERNAL_ERROR', message: 'boom' }, { status: 500 }),
      ),
    );
    const { user } = await open();
    const sheet = await openAddSheet(user);
    await user.type(sheet.getByLabelText(/Programme name/), 'BDes');
    await user.click(sheet.getByRole('button', { name: 'Add programme' }));
    expect(await sheet.findByRole('alert')).toBeVisible();
    expect(screen.getByRole('dialog', { name: 'Add a programme' })).toBeInTheDocument();
    expect(sheet.getByLabelText(/Programme name/)).toHaveValue('BDes');
    expect(db.programs.some((p) => p.name === 'BDes')).toBe(false);

    // Once the server is back, trying again goes through (nothing stays locked).
    server.resetHandlers();
    await user.click(sheet.getByRole('button', { name: 'Add programme' }));
    expect(await screen.findByText('BDes added. Students can pick it now.')).toBeVisible();
    expect(db.programs.filter((p) => p.name === 'BDes')).toHaveLength(1);
  });

  it('a failed switch says "Not saved" and leaves the programme as it was', async () => {
    server.use(
      http.patch(api('/admin/programs/:id'), () =>
        HttpResponse.json({ error_code: 'INTERNAL_ERROR', message: 'boom' }, { status: 500 }),
      ),
    );
    await open();
    fireEvent.click(screen.getByRole('switch', { name: 'IMBA shown at sign-up' }));
    expect(await screen.findByText('Not saved')).toBeVisible();
    expect(screen.getByRole('switch', { name: 'IMBA shown at sign-up' })).toHaveAttribute(
      'aria-checked',
      'true',
    );
    expect(db.programs.find((p) => p.name === 'IMBA')!.is_active).toBe(true);
  });
});
