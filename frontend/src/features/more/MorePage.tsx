import { ChevronRight, LogOut } from 'lucide-react';
import { Link } from 'react-router';
import { VIEW_ONLY_SENTENCE } from '@/auth/roles';
import { useSession } from '@/auth/useSession';
import { Avatar, Button, Card, PageHeader } from '@/components/ui';
import { StaffRoleTag } from '@/features/staff/StaffRoleTag';
import { MORE_NAV, STAFF_NAV, visibleNavItems, type StaffNavId } from '@/layouts/staffNav';
import { isStaffRole } from '@/lib/api/types';

/** One line under each menu item (AM10). */
const DESCRIPTIONS: Partial<Record<StaffNavId, string>> = {
  history: 'Past bookings, no-shows, download',
  venues: 'Players per court, open or closed',
  programs: 'What students pick at sign-up',
  staff: 'Who can use this panel',
  settings: 'Hours, limits, cancel time',
  audit: 'Who changed what, and when',
  help: '2-minute guides for each task',
};

/** AM10 — More: profile card, the "More" pages this role can use (hidden otherwise), Sign out. */
export default function MorePage() {
  const { me, signOut } = useSession();
  const items = [...visibleNavItems(me, MORE_NAV), STAFF_NAV.help];
  const role = me && isStaffRole(me.role) ? me.role : null;

  return (
    <div className="mx-auto max-w-2xl">
      <PageHeader title="More" className="lg:mb-6 max-lg:sr-only" />

      {me && (
        <Card className="mb-4 flex items-center gap-4">
          <Avatar name={me.full_name} tone="gold" size="lg" />
          <div className="min-w-0 flex-1">
            <p className="truncate text-lg font-semibold text-ink">{me.full_name}</p>
            <p className="truncate text-[0.9375rem] text-slate">{me.email}</p>
          </div>
          {role && <StaffRoleTag role={role} className="shrink-0" />}
        </Card>
      )}

      {role === 'view_only' && (
        <p className="mb-4 rounded-xl bg-gold-tint px-4 py-3 text-[0.9375rem] text-ink lg:block">
          {VIEW_ONLY_SENTENCE}
        </p>
      )}

      <Card padding="none" className="mb-4 overflow-hidden">
        <nav aria-label="More pages">
          <ul>
            {items.map((item) => {
              const Icon = item.icon;
              return (
                <li key={item.id} className="border-t border-line first:border-t-0">
                  <Link
                    to={item.to}
                    className="flex min-h-16 items-center gap-4 px-4 py-3 transition-colors hover:bg-offwhite/60"
                  >
                    <span className="flex size-12 shrink-0 items-center justify-center rounded-xl bg-offwhite text-charcoal">
                      <Icon aria-hidden="true" size={24} strokeWidth={2} />
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="block text-lg font-semibold text-ink">{item.label}</span>
                      {DESCRIPTIONS[item.id] && (
                        <span className="block text-[0.9375rem] text-slate">
                          {DESCRIPTIONS[item.id]}
                        </span>
                      )}
                    </span>
                    <ChevronRight
                      aria-hidden="true"
                      size={22}
                      strokeWidth={2}
                      className="text-slate"
                    />
                  </Link>
                </li>
              );
            })}
          </ul>
        </nav>
      </Card>

      <Button variant="secondary" fullWidth leadingIcon={LogOut} onClick={() => void signOut()}>
        Sign out
      </Button>
    </div>
  );
}
