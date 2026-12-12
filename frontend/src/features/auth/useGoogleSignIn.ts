import { useMutation, useQueryClient } from '@tanstack/react-query';
import { isApiError } from '@/lib/api/client';
import { signInWithGoogle } from '@/lib/api/endpoints';
import { getErrorMessage } from '@/lib/api/errors';
import { queryKeys } from '@/lib/api/queryKeys';

/** Shown for `403 DOMAIN_RESTRICTED` on /login (the wording the sign-in screen uses). */
export const DOMAIN_RESTRICTED_COPY = 'Please sign in with your @ahduni.edu.in Google account.';
/** `401 UNAUTHENTICATED` from `POST /auth/google`: the Google token was refused (error-handling.md). */
export const SIGN_IN_FAILED_COPY = "Your Google sign-in didn't work. Please try again.";
export const GOOGLE_ERROR_COPY = "Google sign-in didn't work. Please try again.";
export const GOOGLE_NOT_LOADED_COPY =
  "Google sign-in couldn't load. Check your connection, turn off content blockers for this site, or try another browser.";
export const GOOGLE_NOT_CONFIGURED_COPY =
  "Google sign-in isn't set up for this build yet (VITE_GOOGLE_CLIENT_ID is missing). Please try again later.";

/** The sentence to show under the button for a failed `POST /auth/google`. */
export function signInErrorMessage(error: unknown): string {
  if (isApiError(error, 'DOMAIN_RESTRICTED')) return DOMAIN_RESTRICTED_COPY;
  // Here a 401 means Google's token was not accepted, not that a session ended.
  if (isApiError(error, 'UNAUTHENTICATED')) return SIGN_IN_FAILED_COPY;
  return getErrorMessage(error);
}

/**
 * Google ID token (the `credential` from Google's button) → `POST /auth/google` → session cookies.
 * The returned `Me` goes straight into the `['me']` cache; /login's guard then moves the user on
 * (to `?next=` when it is a safe path, else their home page). The token is never stored.
 */
export function useGoogleSignIn() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (idToken: string) => signInWithGoogle(idToken),
    onSuccess: (me) => {
      queryClient.setQueryData(queryKeys.me, me);
    },
  });
}
