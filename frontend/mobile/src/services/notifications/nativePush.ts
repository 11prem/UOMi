import { requireOptionalNativeModule } from 'expo';
import { PermissionsAndroid, Platform } from 'react-native';

/**
 * The phone's side of push: the native module `UomiPush` (Android, UnifiedPush). It is not in Expo Go, on the web, or in a
 * build made before the module was added, so everything here treats "no module" as a normal case: `loadNativePush`
 * returns null and the app simply has no push, exactly as before.
 */

export type PermissionState = 'granted' | 'denied' | 'undetermined';
export type Distributor = { id: string; name: string; icon?: string; isSaved: boolean };

/** What the native side reports. A registration is what the server needs to reach this phone. */
export type Registered = { type: 'registered'; provider: 'unifiedpush'; endpoint: string; pubKey: string; auth: string };
export type PushEvent =
  | Registered
  | { type: 'registrationFailed'; reason: string }
  | { type: 'unregistered' }
  | { type: 'message' } // a push arrived while the app is running (a tap on a notification is an intent that expo-router opens)
  | { type: 'error'; message: string };

export interface NativePush {
  getPermission(): Promise<PermissionState>;
  requestPermission(): Promise<PermissionState>;
  /** The UnifiedPush apps installed on the phone. */
  getDistributors(): Distributor[];
  getSavedDistributor(): string | null;
  saveDistributor(id: string | null): void;
  /** Ask the chosen distributor for an endpoint. The answer arrives as a `registered` event. */
  register(vapidPublicKey: string | null): Promise<void>;
  /** The last registration the phone was given. It survives restarts, so a registration made while the app was closed is not lost. */
  getRegistration(): Registered | null;
  unregister(): void;
  subscribe(listener: (event: PushEvent) => void): () => void;
}

/** The native module itself. Its permission is asked through React Native below. */
type RawModule = Omit<NativePush, 'subscribe' | 'getPermission' | 'requestPermission'> & {
  addListener(name: 'push', listener: (event: PushEvent) => void): { remove(): void };
};

/** Before Android 13 a notification needs no permission. From 13 on, POST_NOTIFICATIONS is asked at run time. */
const needsAndroidPermission = () => typeof Platform.Version === 'number' && Platform.Version >= 33;

async function androidPermission(): Promise<PermissionState> {
  if (!needsAndroidPermission()) return 'granted';
  return (await PermissionsAndroid.check(PermissionsAndroid.PERMISSIONS.POST_NOTIFICATIONS)) ? 'granted' : 'undetermined';
}

async function androidRequest(): Promise<PermissionState> {
  if (!needsAndroidPermission()) return 'granted';
  const answer = await PermissionsAndroid.request(PermissionsAndroid.PERMISSIONS.POST_NOTIFICATIONS);
  return answer === PermissionsAndroid.RESULTS.GRANTED ? 'granted' : 'denied'; // 'never_ask_again' is a refusal too
}

export function loadNativePush(): NativePush | null {
  if (Platform.OS !== 'android') return null;
  let raw: RawModule | null = null;
  try {
    raw = requireOptionalNativeModule<RawModule>('UomiPush');
  } catch {
    raw = null; // no native runtime at all (a test, the web)
  }
  if (!raw) return null;
  const module = raw;
  return {
    getPermission: androidPermission,
    requestPermission: androidRequest,
    getDistributors: () => module.getDistributors(),
    getSavedDistributor: () => module.getSavedDistributor(),
    saveDistributor: (id) => module.saveDistributor(id),
    register: (vapid) => module.register(vapid),
    getRegistration: () => module.getRegistration(),
    unregister: () => module.unregister(),
    subscribe(listener) {
      const subscription = module.addListener('push', listener);
      return () => subscription.remove();
    },
  };
}
