import { GoogleLogin, GoogleOAuthProvider } from '@react-oauth/google';
import { useEffect, useRef } from 'react';
import { AU_EMAIL_DOMAIN } from '@/lib/constants';

/** How long to wait for Google's script to draw its button before saying it couldn't load. */
export const GOOGLE_LOAD_TIMEOUT_MS = 8000;

export interface GoogleSignInButtonProps {
  clientId: string;
  disabled?: boolean;
  onCredential: (credential: string) => void;
  /** Google's own `onError` (popup closed, FedCM refused, …). */
  onError: () => void;
  /** The button never appeared (script blocked or offline). */
  onLoadTimeout: () => void;
}

/**
 * Google's rendered "Continue with Google" button. The provider (and so Google's script,
 * accounts.google.com/gsi/client) is mounted here only, i.e. only on /login. A custom button
 * through `useGoogleLogin` would give an OAuth access token, not the ID token the API verifies.
 */
export default function GoogleSignInButton({
  clientId,
  disabled,
  onCredential,
  onError,
  onLoadTimeout,
}: GoogleSignInButtonProps) {
  const box = useRef<HTMLDivElement>(null);
  const timeoutRef = useRef(onLoadTimeout);
  useEffect(() => {
    timeoutRef.current = onLoadTimeout;
  });

  useEffect(() => {
    const timer = setTimeout(() => {
      // Google draws an iframe (or a div[role=button]) inside the container once it has loaded.
      if (!box.current?.querySelector('iframe, [role="button"]')) timeoutRef.current();
    }, GOOGLE_LOAD_TIMEOUT_MS);
    return () => clearTimeout(timer);
  }, []);

  return (
    <GoogleOAuthProvider clientId={clientId} locale="en-IN">
      <div
        ref={box}
        className={disabled ? 'pointer-events-none opacity-60' : undefined}
        aria-busy={disabled || undefined}
      >
        <div className="flex min-h-10 justify-center">
          <GoogleLogin
            onSuccess={({ credential }) => {
              if (credential) onCredential(credential);
              else onError();
            }}
            onError={onError}
            hosted_domain={AU_EMAIL_DOMAIN}
            text="continue_with"
            size="large"
            shape="rectangular"
          />
        </div>
      </div>
    </GoogleOAuthProvider>
  );
}
