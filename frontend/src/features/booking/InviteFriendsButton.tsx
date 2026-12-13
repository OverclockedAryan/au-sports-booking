import { Link2, Share2 } from 'lucide-react';
import { useState } from 'react';
import { Button, useToast, type ButtonSize, type ButtonVariant } from '@/components/ui';
import { invitePath, inviteText } from './bookingUtils';
import { shareOrCopy } from './invite';

export interface InviteFriendsButtonProps {
  sportId: number;
  venueId: number;
  start: string;
  sportName: string;
  courtName: string;
  variant?: ButtonVariant;
  size?: ButtonSize;
  fullWidth?: boolean;
  className?: string;
}

/**
 * Shares a link to this exact slot (`/book?sport=&venue=&start=`). Each friend signs in and books
 * their own spot, so quotas and ID checks apply to everyone (Rule 8). Falls back to copying.
 */
export function InviteFriendsButton({
  sportId,
  venueId,
  start,
  sportName,
  courtName,
  variant = 'soft',
  size = 'md',
  fullWidth,
  className,
}: InviteFriendsButtonProps) {
  const toast = useToast();
  const [busy, setBusy] = useState(false);

  async function invite() {
    const url = new URL(invitePath(sportId, venueId, start), window.location.origin).toString();
    setBusy(true);
    const result = await shareOrCopy({
      title: `${sportName} · ${courtName}`,
      text: inviteText(sportName, courtName, start),
      url,
    });
    setBusy(false);
    if (result === 'copied') {
      toast.show({ id: 'invite-link', message: 'Link copied', icon: Link2 });
    } else if (result === 'failed') {
      toast.show({
        id: 'invite-link',
        message: (
          <span className="flex flex-col gap-2">
            <label htmlFor="invite-link-field">We couldn&apos;t copy the link. Copy it here:</label>
            <input
              id="invite-link-field"
              readOnly
              value={url}
              onFocus={(event) => event.currentTarget.select()}
              className="w-full min-w-0 rounded-md border border-line bg-white px-2 py-2 text-ink"
            />
          </span>
        ),
        icon: Link2,
        duration: 20_000,
      });
    }
  }

  return (
    <Button
      variant={variant}
      size={size}
      fullWidth={fullWidth}
      leadingIcon={Share2}
      disabled={busy}
      onClick={() => void invite()}
      className={className}
    >
      Invite friends
    </Button>
  );
}
