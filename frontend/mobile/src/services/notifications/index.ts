import { useEffect, useSyncExternalStore } from 'react';
import { AppState, Linking } from 'react-native';
import AsyncStorage from '@react-native-async-storage/async-storage';
import { router } from 'expo-router';
import { useSession, currentServices } from '../../state/session';
import { refreshPassively } from '../livePoll';
import { routeFromLink, setPendingRoute, takePendingRoute } from './links';
import { loadNativePush } from './nativePush';
import { createPushManager } from './pushManager';

export type { PushStatus } from './pushManager';

/** The one push manager of the app (see pushManager.ts). It does nothing in a build without the native push module. */
export const pushManager = createPushManager({
  native: loadNativePush(),
  services: currentServices,
  notificationsOn: async () => (await currentServices().profile.getPreferences()).notificationsOn,
  storage: AsyncStorage,
  onMessage: () => void refreshPassively(), // the bell badge and the lists: a push arriving is not the person doing something
});

/**
 * Keeps this phone registered while someone is signed in: on sign-in and each time the app comes back to the foreground
 * (which also refreshes "last seen" and picks up an address that changed), and keeps a tapped notification's screen for after sign-in.
 * Mounted once, in the root layout.
 */
export function usePushLifecycle() {
  const signedIn = useSession((s) => s.user !== null);

  useEffect(() => pushManager.start(), []);

  useEffect(() => {
    if (!signedIn) return;
    const waiting = takePendingRoute();
    if (waiting) router.push(waiting); // a tap that arrived while signed out
    void pushManager.sync();
    const subscription = AppState.addEventListener('change', (state) => state === 'active' && void pushManager.sync());
    return () => subscription.remove();
  }, [signedIn]);

  // Android hands a tap to the app as a link. While signed in, expo-router opens it by itself; while signed out its auth
  // guard would drop it, so it is kept for after the next sign-in.
  useEffect(() => {
    const keep = (url: string | null | undefined) => {
      if (useSession.getState().user) return;
      const route = routeFromLink(url);
      if (route) setPendingRoute(route);
    };
    Linking.getInitialURL().then(keep).catch(() => {});
    const subscription = Linking.addEventListener('url', (event) => keep(event.url));
    return () => subscription.remove();
  }, []);
}

/** The status and the installed UnifiedPush apps, for the Profile screen. Re-renders when the status changes. */
export function usePushStatus() {
  const status = useSyncExternalStore(pushManager.subscribe, pushManager.status);
  return { status, distributors: pushManager.distributors(), saved: pushManager.savedDistributor(), choose: pushManager.chooseDistributor };
}
