import { useEffect } from 'react';
import { AppState } from 'react-native';
import type { QueryClient } from '@tanstack/react-query';
import { currentServices, useSession } from '../state/session';
import { LIVE_REFRESH_MS, qk, queryClient } from './queries';
import type { Services } from './types';

/**
 * The 30-second fallback poll of the bell badge and the notification lists, for when a push does not arrive.
 *
 * It must not keep a person signed in: a request normally counts as "the person did something" (it restarts the idle timer
 * here and on the server), so a poll every 30 seconds would stop the idle sign-out from ever happening while the app is open.
 * These reads are therefore `passive` (see `request` in server/http.ts): they are checked like any other request, so an
 * idle session is still ended by its next poll, but they never restart the idle clock or renew an expired sign-in.
 *
 * It replaces `refetchInterval` on the screens' queries: react-query's own timer refetch cannot be told apart from a real
 * one, so it would have counted as activity. The poll fetches what the screens show, and writes it into their cache.
 */
const POLLS: { key: readonly unknown[]; read: (services: Services) => Promise<unknown> }[] = [
  { key: qk.unread, read: (services) => services.notifications.unreadCount({ passive: true }) },
  { key: qk.notifications, read: (services) => services.notifications.list({ passive: true }) },
];

/**
 * Re-read, passively, whatever a screen is showing right now. Nothing is read for a screen that is not mounted. A failed or
 * skipped poll changes nothing on screen: the last data stays, and the next poll tries again.
 */
export async function refreshPassively(client: QueryClient = queryClient, services: Services = currentServices()): Promise<void> {
  await Promise.all(
    POLLS.map(async ({ key, read }) => {
      const query = client.getQueryCache().find({ queryKey: key, exact: true });
      if (!query || query.getObserversCount() === 0) return;
      try {
        client.setQueryData(key, await read(services));
      } catch {
        // offline, or the sign-in needs renewing (passive_skipped): the screen keeps what it has. A session the server has
        // ended is not handled here: the HTTP layer already signed the person out.
      }
    }),
  );
}

/** Polls every LIVE_REFRESH_MS while someone is signed in and the app is on screen. Mounted once, in the root layout. */
export function useLivePoll() {
  const signedIn = useSession((s) => s.user !== null);
  useEffect(() => {
    if (!signedIn) return;
    const timer = setInterval(() => {
      if (AppState.currentState === 'active') void refreshPassively();
    }, LIVE_REFRESH_MS);
    return () => clearInterval(timer);
  }, [signedIn]);
}
