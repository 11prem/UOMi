import type { PushDeviceRef, PushRegistration, Services } from '../types';
import type { Distributor, NativePush, PushEvent, Registered } from './nativePush';

/**
 * What the Profile screen shows, and what each value means:
 *   unsupported        this build has no push module (Expo Go, the web, an older build): the app works as before
 *   off                the Notifications switch is off: this phone is unregistered
 *   server-off         the server has push switched off, has no VAPID key yet, or is an older server
 *   denied             the person refused the system permission
 *   needs-distributor  no UnifiedPush app is chosen yet (none installed, or several to choose from)
 *   registering        asked the distributor; waiting for the address
 *   active             the server knows this phone
 *   error              the server could not be reached or refused; it is tried again the next time the app opens
 */
export type PushStatus = 'unsupported' | 'off' | 'server-off' | 'denied' | 'needs-distributor' | 'registering' | 'active' | 'error';

type KeyValueStore = { getItem(key: string): Promise<string | null>; setItem(key: string, value: string): Promise<void>; removeItem(key: string): Promise<void> };

export type PushManagerDeps = {
  native: NativePush | null;
  services: () => Services;
  /** The Notifications switch (it is the phone's own setting). */
  notificationsOn: () => Promise<boolean>;
  storage: KeyValueStore;
  /** A push arrived while the app is open: refresh the lists. */
  onMessage?: () => void;
};

const STORED_KEY = 'uomi.push.registered';
/** A distributor that needs Google to deliver is not "no Google". The Play Store build of ntfy cannot be told apart from the
 * F-Droid one by its package name, so the Profile screen also tells people to install the F-Droid build. */
const GOOGLE_DEPENDENT = /fcm|firebase|google|gms/i;

export function createPushManager(deps: PushManagerDeps) {
  const { native } = deps;
  let status: PushStatus = native ? 'off' : 'unsupported';
  const watchers = new Set<() => void>();
  let running: Promise<void> | null = null;

  const set = (next: PushStatus) => {
    if (next === status) return;
    status = next;
    watchers.forEach((w) => w());
  };

  const usable = (list: Distributor[]) => list.filter((d) => !GOOGLE_DEPENDENT.test(d.id));
  const refOf = (r: Registered): PushDeviceRef => ({ endpoint: r.endpoint });

  async function remember(ref: PushDeviceRef) {
    await deps.storage.setItem(STORED_KEY, JSON.stringify(ref)).catch(() => {});
  }
  async function recall(): Promise<PushDeviceRef | null> {
    try {
      const raw = await deps.storage.getItem(STORED_KEY);
      return raw ? (JSON.parse(raw) as PushDeviceRef) : null;
    } catch {
      return null;
    }
  }

  /** Tell the server about this phone. A failure is not final: the next launch tries again. */
  async function send(r: Registered): Promise<void> {
    const registration: PushRegistration = { provider: 'unifiedpush', platform: 'android', endpoint: r.endpoint, pubKey: r.pubKey, auth: r.auth };
    try {
      await deps.services().devices.register(registration);
      await remember(refOf(r));
      set('active');
    } catch {
      set('error');
    }
  }

  async function run(): Promise<void> {
    if (!native) return set('unsupported');
    if (!(await deps.notificationsOn().catch(() => true))) {
      await unregister();
      return set('off');
    }

    let config;
    try {
      config = await deps.services().devices.config();
    } catch {
      return set('error'); // offline, or a server from before push existed
    }
    const vapid = config.unifiedpush.vapidPublicKey;
    if (!config.enabled || !config.unifiedpush.available || !vapid) return set('server-off');

    let permission = await native.getPermission();
    if (permission === 'undetermined') permission = await native.requestPermission();
    if (permission !== 'granted') return set('denied');

    if (!native.getSavedDistributor()) {
      const found = usable(native.getDistributors());
      if (found.length !== 1) return set('needs-distributor'); // none installed, or the person has to pick one
      native.saveDistributor(found[0].id);
    }

    set('registering');
    const known = native.getRegistration(); // the address may have arrived while the app was closed
    if (known) await send(known);
    await native.register(vapid).catch(() => set('error'));
  }

  /** Bring this phone in line with the switch, the permission and the server. Safe to call often: one run at a time. */
  function sync(): Promise<void> {
    if (!running) running = run().catch(() => set('error')).finally(() => (running = null));
    return running;
  }

  /** Forget this phone (sign-out, or the switch turned off): tell the server first, while the sign-in still works. */
  async function unregister(): Promise<void> {
    const ref = (await recall()) ?? (native?.getRegistration() ? refOf(native.getRegistration() as Registered) : null);
    if (ref) await deps.services().devices.unregister(ref).catch(() => {}); // an unreachable server is cleaned up by its own timeout
    await deps.storage.removeItem(STORED_KEY).catch(() => {});
    native?.unregister();
  }

  async function handleEvent(event: PushEvent): Promise<void> {
    switch (event.type) {
      case 'registered':
        return send(event);
      case 'registrationFailed':
      case 'error':
        if (status === 'registering') set('error');
        return;
      case 'unregistered': // the person removed UOMi in their distributor app
        await unregister();
        if (status !== 'off') set('needs-distributor');
        return;
      case 'message':
        deps.onMessage?.();
        return;
    }
  }

  /** Start listening to the native side. Returns the function that stops it. */
  function start(): () => void {
    if (!native) return () => {};
    return native.subscribe((event) => void handleEvent(event));
  }

  async function chooseDistributor(id: string): Promise<void> {
    native?.saveDistributor(id); // the phone forgets the old address; the next register asks the new distributor
    await sync();
  }

  return {
    status: () => status,
    distributors: (): Distributor[] => (native ? usable(native.getDistributors()) : []),
    savedDistributor: () => native?.getSavedDistributor() ?? null,
    subscribe(listener: () => void) {
      watchers.add(listener);
      return () => void watchers.delete(listener);
    },
    start,
    sync,
    unregister,
    chooseDistributor,
    handleEvent,
  };
}

export type PushManager = ReturnType<typeof createPushManager>;
