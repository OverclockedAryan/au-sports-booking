import { lazy, Suspense, useState } from 'react';
import {
  CalendarCheck,
  IdCard,
  LogIn,
  ShieldCheck,
  TriangleAlert,
  type LucideIcon,
} from 'lucide-react';
import { Logo } from '@/components/brand/Logo';
import { Banner, Button } from '@/components/ui';
import { AU_EMAIL_DOMAIN } from '@/lib/constants';
import { env } from '@/lib/env';
import {
  GOOGLE_ERROR_COPY,
  GOOGLE_NOT_CONFIGURED_COPY,
  GOOGLE_NOT_LOADED_COPY,
  signInErrorMessage,
  useGoogleSignIn,
} from './useGoogleSignIn';

const GoogleSignInButton = lazy(() => import('./GoogleSignInButton'));

const HOW_IT_WORKS: Array<{ icon: LucideIcon; text: string }> = [
  { icon: LogIn, text: 'Sign in with your AU Google account' },
  { icon: IdCard, text: 'Upload your ID card once — staff approve it' },
  { icon: CalendarCheck, text: 'Pick a court and time, tap Book' },
];

/** S01 — Sign in: one action (Google, AU accounts only) and how the app works in 3 steps. */
export default function LoginPage() {
  const signIn = useGoogleSignIn();
  const [notice, setNotice] = useState<string | null>(null);
  const message = signIn.isError ? signInErrorMessage(signIn.error) : notice;

  return (
    <main id="main" className="min-h-dvh bg-canvas">
      <section className="on-dark bg-au-red text-white">
        <div className="mx-auto max-w-lg px-6 pt-14 pb-32 md:pt-20 md:pb-36">
          <Logo variant="horizontal" tone="white" height={48} />
          <h1 className="mt-10 font-display text-[2.5rem] leading-[1.1] font-bold md:text-5xl">
            Book a sports court in under a minute
          </h1>
          <p className="mt-5 text-lg text-white/85">
            Badminton, tennis, table tennis and more at AU sports facilities.
          </p>
        </div>
      </section>

      <div className="mx-auto -mt-20 max-w-lg px-4 pb-12">
        <div className="rounded-3xl bg-white p-6 shadow-xl md:p-8">
          {env.authMocked ? (
            <Button
              variant="secondary"
              fullWidth
              loading={signIn.isPending}
              onClick={() => signIn.mutate('mock-google-id-token')}
              className="min-h-14 rounded-xl border-2 px-3 text-[1.0625rem] sm:text-lg"
            >
              {signIn.isPending ? 'Signing you in…' : 'Continue with AU Google account (mock)'}
            </Button>
          ) : env.googleClientId ? (
            <Suspense fallback={<p className="text-center text-slate">Loading Google sign-in…</p>}>
              <GoogleSignInButton
                clientId={env.googleClientId}
                disabled={signIn.isPending}
                onCredential={(credential) => {
                  setNotice(null);
                  signIn.mutate(credential);
                }}
                onError={() => setNotice(GOOGLE_ERROR_COPY)}
                onLoadTimeout={() => setNotice(GOOGLE_NOT_LOADED_COPY)}
              />
            </Suspense>
          ) : (
            <Banner
              tone="danger"
              title="Sign-in isn't available"
              text={GOOGLE_NOT_CONFIGURED_COPY}
            />
          )}

          <div role="status" aria-live="polite" className="mt-3 text-center">
            {signIn.isPending && <p className="text-slate">Signing you in…</p>}
            {message && !signIn.isPending && (
              <p className="flex items-start justify-center gap-2 text-left font-semibold text-danger">
                <TriangleAlert aria-hidden="true" size={20} className="mt-0.5 shrink-0" />
                {message}
              </p>
            )}
          </div>

          <p className="mt-4 flex items-center gap-2.5 text-[0.9375rem] text-slate">
            <ShieldCheck
              aria-hidden="true"
              size={22}
              strokeWidth={2}
              className="shrink-0 text-green"
            />
            Only @{AU_EMAIL_DOMAIN} accounts can sign in
          </p>

          <h2 className="mt-8 text-sm font-bold tracking-wider text-slate uppercase">
            How it works
          </h2>
          <ol className="mt-4 flex flex-col gap-4">
            {HOW_IT_WORKS.map(({ icon: Icon, text }) => (
              <li key={text} className="flex items-center gap-4 text-[1.0625rem] text-ink">
                <span
                  aria-hidden="true"
                  className="flex size-12 shrink-0 items-center justify-center rounded-full bg-au-red-tint text-au-red"
                >
                  <Icon size={22} strokeWidth={2} />
                </span>
                {text}
              </li>
            ))}
          </ol>
        </div>
      </div>
    </main>
  );
}
