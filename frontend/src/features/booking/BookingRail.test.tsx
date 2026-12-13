import { screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { makeMe, renderWithProviders } from '@/test/utils';
import { BookingRail } from './BookingRail';

function renderRail(sharedSpots: boolean) {
  renderWithProviders(
    <BookingRail
      bookings={[]}
      loading={false}
      settings={makeMe().settings}
      serverNow={undefined}
      quota={null}
      sharedSpots={sharedSpots}
    />,
  );
  return screen.getByRole('region', { name: 'What the times mean' });
}

describe('BookingRail — what the times mean', () => {
  it('explains whole courts when every court on the board is one (#61, #152)', () => {
    const key = renderRail(false);

    expect(
      within(key).getByText('Available: Nobody has booked the court yet.'),
    ).toBeInTheDocument();
    expect(within(key).getByText('Booked: Someone has booked the court.')).toBeInTheDocument();
    expect(within(key).getByText("Yours: You're in: you booked the court.")).toBeInTheDocument();
    expect(within(key).getByText(/^Closed:/)).toBeInTheDocument();
    expect(within(key).getByText(/^Limit:/)).toBeInTheDocument();
    // No shared-spots words or dot meters for whole courts.
    expect(within(key).queryByText(/left|Last spot|Full/)).not.toBeInTheDocument();
  });

  it('explains shared spots only when a court on the board has them', () => {
    const key = renderRail(true);

    expect(
      within(key).getByText(
        '2 left: Spots are free. Filled dots show how many players have booked.',
      ),
    ).toBeInTheDocument();
    expect(within(key).getByText('Last spot: Only 1 spot is left.')).toBeInTheDocument();
    expect(within(key).getByText('Full: Every spot is booked.')).toBeInTheDocument();
    expect(within(key).queryByText(/^Available:/)).not.toBeInTheDocument();
  });
});
