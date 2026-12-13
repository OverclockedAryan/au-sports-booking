import { screen, waitFor, within } from '@testing-library/react';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { db, resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { renderApp } from '@/test/app';

beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => {
  server.resetHandlers();
  server.events.removeAllListeners();
});
afterAll(() => server.close());
beforeEach(() => resetDb());

/** Every non-GET request to /admin/programs, with its CSRF header. */
function mutations() {
  const seen: Array<{ method: string; path: string; csrf: string | null }> = [];
  server.events.on('request:start', ({ request }) => {
    const url = new URL(request.url);
    if (request.method !== 'GET' && url.pathname.includes('/admin/programs')) {
      seen.push({
        method: request.method,
        path: url.pathname,
        csrf: request.headers.get('X-CSRF-Token'),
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

describe('Programmes', () => {
  it('lists active programmes first, alphabetically, then hidden ones', async () => {
    db.programs.find((p) => p.name === 'BA')!.is_active = false;
    await open();
    const names = screen
      .getAllByRole('listitem')
      .map((li) => li.querySelector('p')?.textContent)
      .filter(Boolean);
    expect(names.at(-1)).toBe('BA');
    expect(names.slice(0, 3)).toEqual(['BBA', 'BCom', 'BSc']);
    expect(screen.getByText('Hidden from sign-up')).toBeInTheDocument();
  });

  it('shows no programme length anywhere (ADR-012: programmes are names only)', async () => {
    await open();
    expect(screen.queryByRole('button', { name: /Length of/ })).not.toBeInTheDocument();
    expect(screen.queryByText(/\d+ years?/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Programme length/)).not.toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Unsaved changes' })).not.toBeInTheDocument();
  });

  it('adds a programme with just a name; no length is sent or stored', async () => {
    const bodies: unknown[] = [];
    server.events.on('request:start', ({ request }) => {
      if (request.method === 'POST' && new URL(request.url).pathname.endsWith('/admin/programs')) {
        void request
          .clone()
          .json()
          .then((body) => bodies.push(body));
      }
    });
    const { user } = await open();
    await user.click(screen.getByRole('button', { name: 'Add a programme' }));
    const sheet = await screen.findByRole('dialog', { name: 'Add a programme' });
    expect(within(sheet).queryByText('How long it lasts')).not.toBeInTheDocument();

    await user.type(within(sheet).getByLabelText(/Programme name/), 'BDes');
    await user.click(within(sheet).getByRole('button', { name: 'Add programme' }));
    expect(await screen.findByText('BDes added. Students can pick it now.')).toBeVisible();
    expect(bodies).toEqual([{ name: 'BDes', is_active: true }]);
    expect(db.programs.find((p) => p.name === 'BDes')).toEqual({
      id: expect.any(Number) as number,
      name: 'BDes',
      is_active: true,
    });
  });

  it('says a programme does not change how long access lasts, and adds with the CSRF header', async () => {
    const seen = mutations();
    const { user } = await open();
    expect(screen.getByText(/A programme doesn't change how long access lasts/)).toBeVisible();
    await user.click(screen.getByRole('button', { name: 'Add a programme' }));
    const sheet = await screen.findByRole('dialog', { name: 'Add a programme' });
    // Only the name: no length field of any kind.
    expect(within(sheet).getAllByRole('textbox')).toHaveLength(1);
    expect(within(sheet).queryByRole('spinbutton')).not.toBeInTheDocument();
    await user.type(within(sheet).getByLabelText(/Programme name/), 'BDes');
    await user.click(within(sheet).getByRole('button', { name: 'Add programme' }));
    expect(await screen.findByText('BDes added. Students can pick it now.')).toBeVisible();
    expect(seen).toEqual([
      { method: 'POST', path: '/api/v1/admin/programs', csrf: 'mock-csrf-token' },
    ]);
  });

  it('"Cancel" on the rename sheet sends nothing', async () => {
    const seen = mutations();
    const { user } = await open();
    await user.click(screen.getByRole('button', { name: 'Rename BSc' }));
    const sheet = await screen.findByRole('dialog', { name: 'Rename BSc' });
    await user.type(within(sheet).getByLabelText(/Programme name/), ' (Hons)');
    await user.click(within(sheet).getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(seen).toEqual([]);
    expect(db.programs.find((p) => p.name === 'BSc')).toBeDefined();
  });

  it('hides a programme from sign-up and says students on it are not affected', async () => {
    const { user } = await open();
    await user.click(screen.getByRole('switch', { name: 'IMBA shown at sign-up' }));
    expect(
      await screen.findByText(
        'IMBA is hidden from sign-up. Students already on it are not affected.',
      ),
    ).toBeVisible();
    expect(db.programs.find((p) => p.name === 'IMBA')!.is_active).toBe(false);
  });

  it('asks for a name, refuses a duplicate in plain words and keeps the sheet open', async () => {
    const { user } = await open();
    await user.click(screen.getByRole('button', { name: 'Add a programme' }));
    const sheet = await screen.findByRole('dialog', { name: 'Add a programme' });
    await user.click(within(sheet).getByRole('button', { name: 'Add programme' }));
    expect(within(sheet).getByText('Give the programme a name.')).toBeVisible();

    await user.type(within(sheet).getByLabelText(/Programme name/), ' btech ');
    await user.click(within(sheet).getByRole('button', { name: 'Add programme' }));
    expect(await within(sheet).findByText(/already/i)).toBeVisible();
    expect(screen.getByRole('dialog', { name: 'Add a programme' })).toBeInTheDocument();
    expect(db.programs.filter((p) => p.name.toLowerCase() === 'btech')).toHaveLength(1);
  });

  it('adds an RTL / emoji name once, even on a double-click', async () => {
    const seen = mutations();
    const { user } = await open();
    await user.click(screen.getByRole('button', { name: 'Add a programme' }));
    const sheet = await screen.findByRole('dialog', { name: 'Add a programme' });
    await user.type(within(sheet).getByLabelText(/Programme name/), 'دراسات 🏸 Studies');
    await user.dblClick(within(sheet).getByRole('button', { name: 'Add programme' }));
    expect(
      await screen.findByText('دراسات 🏸 Studies added. Students can pick it now.'),
    ).toBeVisible();
    expect(seen.filter((r) => r.method === 'POST')).toHaveLength(1);
    expect(db.programs.filter((p) => p.name === 'دراسات 🏸 Studies')).toHaveLength(1);
    await waitFor(() => expect(screen.getByText('دراسات 🏸 Studies')).toBeInTheDocument());
  });

  it('caps the name at 60 characters', async () => {
    const { user } = await open();
    await user.click(screen.getByRole('button', { name: 'Add a programme' }));
    const sheet = await screen.findByRole('dialog', { name: 'Add a programme' });
    const input = within(sheet).getByLabelText(/Programme name/);
    await user.click(input);
    await user.paste('X'.repeat(500));
    expect((input as HTMLInputElement).value).toHaveLength(60);
  });

  it('renames with the keyboard only (Enter submits the form)', async () => {
    const { user } = await open();
    await user.click(screen.getByRole('button', { name: 'Rename BCom' }));
    const sheet = await screen.findByRole('dialog', { name: 'Rename BCom' });
    const input = within(sheet).getByLabelText(/Programme name/);
    await user.clear(input);
    await user.type(input, 'B.Com (Hons){Enter}');
    expect(await screen.findByText('B.Com (Hons) saved.')).toBeVisible();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });
});
