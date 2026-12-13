import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { queryKeys } from '@/lib/api/queryKeys';
import type { Me, Program } from '@/lib/api/types';
import { server } from '@/mocks/node';
import { api } from '@/mocks/utils';
import { createMemoryRouter, RouterProvider } from 'react-router';
import {
  createTestQueryClient,
  makeMe,
  makeSession,
  renderRoutes,
  renderWithProviders,
} from '@/test/utils';
import DetailsPage from './DetailsPage';
import { loadDetailsDraft } from './draft';

const PROGRAMS: Program[] = [
  { id: 1, name: 'BTech' },
  { id: 4, name: 'BBA' },
];

const NEW_STUDENT = makeMe({
  id: 'u-new',
  full_name: 'Tanvi Kapoor',
  email: 'tanvi.kapoor@ahduni.edu.in',
  verification_status: 'PENDING',
  onboarding_complete: false,
  program: null,
  admission_year: null,
  verified_until: null,
});

function renderDetails(me: Me, programs: Program[] | null = PROGRAMS) {
  const queryClient = createTestQueryClient();
  if (programs) queryClient.setQueryData(queryKeys.programs, programs);
  return renderRoutes(
    [
      { path: '/onboarding/details', element: <DetailsPage /> },
      { path: '/onboarding/photos', element: <p>Photos step</p> },
    ],
    { initialPath: '/onboarding/details', session: makeSession(me), queryClient },
  );
}

beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => {
  server.resetHandlers();
  vi.useRealTimers();
});
afterAll(() => server.close());
beforeEach(() => sessionStorage.clear());

const yearOptions = () =>
  within(screen.getByLabelText('Year you joined AU'))
    .getAllByRole('option')
    .map((option) => option.getAttribute('value'))
    .filter(Boolean)
    .map(Number);

describe('DetailsPage (S02)', () => {
  it('shows the Google name and email read-only', () => {
    renderDetails(NEW_STUDENT);
    expect(
      screen.getByRole('heading', { level: 1, name: 'Tell us about your course' }),
    ).toBeInTheDocument();
    // ADR-012: the programme no longer decides how long access lasts.
    expect(
      screen.getByText('Sports office staff check this against your ID card.'),
    ).toBeInTheDocument();
    expect(screen.queryByText(/how long your access lasts/)).not.toBeInTheDocument();
    expect(screen.getByText('Tanvi Kapoor')).toBeInTheDocument();
    expect(screen.getByText('tanvi.kapoor@ahduni.edu.in')).toBeInTheDocument();
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
  });

  it('explains what is missing instead of moving on', async () => {
    const user = userEvent.setup();
    renderDetails(NEW_STUDENT);

    await user.click(screen.getByRole('button', { name: 'Next: ID card photos' }));

    expect(screen.getByText('Choose your programme')).toBeInTheDocument();
    expect(screen.getByText('Choose the year you joined AU')).toBeInTheDocument();
    const programme = screen.getByLabelText('Your programme');
    expect(programme).toHaveAttribute('aria-invalid', 'true');
    expect(programme).toHaveFocus();
    expect(screen.queryByText('Photos step')).not.toBeInTheDocument();

    // Fixing one field clears its error; the other stays.
    await user.selectOptions(programme, 'BBA');
    await user.click(screen.getByRole('button', { name: 'Next: ID card photos' }));
    expect(screen.queryByText('Choose your programme')).not.toBeInTheDocument();
    expect(screen.getByText('Choose the year you joined AU')).toBeInTheDocument();
    expect(screen.getByLabelText('Year you joined AU')).toHaveFocus();
  });

  it('keeps the choices for the photos step and moves on', async () => {
    const user = userEvent.setup();
    renderDetails(NEW_STUDENT);

    await user.selectOptions(screen.getByLabelText('Your programme'), 'BTech');
    await user.selectOptions(screen.getByLabelText('Year you joined AU'), '2024');
    await user.click(screen.getByRole('button', { name: 'Next: ID card photos' }));

    expect(await screen.findByText('Photos step')).toBeInTheDocument();
    expect(loadDetailsDraft()).toEqual({ program_id: 1, admission_year: 2024 });
  });

  it('pre-fills what the server knows when re-checking an ID', () => {
    renderDetails(
      makeMe({
        verification_status: 'EXPIRED',
        program: { id: 4, name: 'BBA' },
        admission_year: 2022,
      }),
    );
    expect(screen.getByLabelText('Your programme')).toHaveValue('4');
    expect(screen.getByLabelText('Year you joined AU')).toHaveValue('2022');
  });

  it('offers exactly the years the API accepts, by the IST year', () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    // 11:59:59 PM IST on 31 Dec: still 2026.
    vi.setSystemTime(new Date('2026-12-31T18:29:59Z'));
    const first = renderDetails(NEW_STUDENT);
    expect(yearOptions()).toEqual([
      2026, 2025, 2024, 2023, 2022, 2021, 2020, 2019, 2018, 2017, 2016,
    ]);
    first.unmount();

    // Midnight IST: already 2027 in India while it is still 2026 in UTC.
    vi.setSystemTime(new Date('2026-12-31T18:30:00Z'));
    renderDetails(NEW_STUDENT);
    expect(yearOptions()[0]).toBe(2027);
    expect(yearOptions().at(-1)).toBe(2017);
    expect(yearOptions()).toHaveLength(11);
  });

  it('treats a saved year the API would refuse as not chosen', () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date('2026-12-11T12:00:00+05:30'));
    renderDetails(
      makeMe({ verification_status: 'EXPIRED', admission_year: 2015, program: PROGRAMS[0] }),
    );
    expect(screen.getByLabelText('Year you joined AU')).toHaveValue('');
    expect(screen.getByLabelText('Your programme')).toHaveValue('1');
  });

  it('says when no programmes are set up yet and does not move on', async () => {
    const user = userEvent.setup();
    renderDetails(NEW_STUDENT, []);
    expect(
      screen.getByText(
        "Programmes haven't been set up yet. Please try again later or visit the sports office.",
      ),
    ).toBeInTheDocument();
    const next = screen.getByRole('button', { name: 'Next: ID card photos' });
    expect(next).toBeDisabled();
    await user.click(next);
    expect(screen.queryByText('Photos step')).not.toBeInTheDocument();
  });

  it('offers Try again when the programmes fail to load', async () => {
    const user = userEvent.setup();
    server.use(
      http.get(
        api('/programs'),
        () =>
          HttpResponse.json(
            { error_code: 'SERVER_ERROR', message: 'Internal error' },
            { status: 500 },
          ),
        { once: true },
      ),
    );
    renderDetails(NEW_STUDENT, null);
    expect(await screen.findByText("We couldn't load the list of programmes.")).toBeVisible();
    expect(screen.getByRole('button', { name: 'Next: ID card photos' })).toBeDisabled();

    await user.click(screen.getByRole('button', { name: 'Try again' }));
    // The mock API's real list this time.
    expect(await screen.findByLabelText('Your programme')).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'BBA' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Next: ID card photos' })).toBeEnabled();
  });

  it("does not offer a programme that is no longer active, even if it was the student's", () => {
    renderDetails(
      makeMe({
        verification_status: 'REVOKED',
        program: { id: 9, name: 'Closed programme' },
        admission_year: 2024,
      }),
    );
    expect(screen.getByLabelText('Your programme')).toHaveValue('');
    expect(screen.queryByRole('option', { name: 'Closed programme' })).not.toBeInTheDocument();
  });

  it('ignores a draft in storage that is not two whole numbers', () => {
    for (const raw of ['{', '{"program_id":"1","admission_year":2024}', 'null', '[]']) {
      sessionStorage.setItem('onboarding-draft', raw);
      const view = renderDetails(NEW_STUDENT);
      expect(screen.getByLabelText('Your programme')).toHaveValue('');
      view.unmount();
    }
  });

  it("shows the API's message from step 2 once, as one alert", () => {
    const queryClient = createTestQueryClient();
    queryClient.setQueryData(queryKeys.programs, PROGRAMS);
    const router = createMemoryRouter([{ path: '/onboarding/details', element: <DetailsPage /> }], {
      initialEntries: [
        { pathname: '/onboarding/details', state: { notice: 'Choose the year you joined AU.' } },
      ],
    });
    renderWithProviders(<RouterProvider router={router} />, {
      session: makeSession(NEW_STUDENT),
      queryClient,
    });

    const alerts = screen.getAllByRole('alert');
    expect(alerts).toHaveLength(1);
    expect(alerts[0]).toHaveTextContent('Check your details');
    expect(alerts[0]).toHaveTextContent('Choose the year you joined AU.');
  });

  it('shows no notice for anything but a message string in the history state', () => {
    for (const notice of [undefined, '', 42, { html: '<b>x</b>' }]) {
      const router = createMemoryRouter(
        [{ path: '/onboarding/details', element: <DetailsPage /> }],
        { initialEntries: [{ pathname: '/onboarding/details', state: { notice } }] },
      );
      const queryClient = createTestQueryClient();
      queryClient.setQueryData(queryKeys.programs, PROGRAMS);
      const view = renderWithProviders(<RouterProvider router={router} />, {
        session: makeSession(NEW_STUDENT),
        queryClient,
      });
      expect(screen.queryByRole('alert')).not.toBeInTheDocument();
      view.unmount();
    }
  });
});
