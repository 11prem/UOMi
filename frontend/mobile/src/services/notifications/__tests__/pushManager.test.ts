import type { PushConfig, PushRegistration, Services } from '../../types';
import type { Distributor, NativePush, PermissionState, PushEvent, Registered } from '../nativePush';
import { createPushManager, type PushStatus } from '../pushManager';

// ---- fakes ----

const NTFY: Distributor = { id: 'io.heckel.ntfy', name: 'ntfy', isSaved: false };
const NEXTPUSH: Distributor = { id: 'org.unifiedpush.distributor.nextpush', name: 'NextPush', isSaved: false };
const GOOGLE: Distributor = { id: 'com.example.fcm.distributor', name: 'Google thing', isSaved: false };

const ANDROID_ON: PushConfig = { enabled: true, unifiedpush: { available: true, vapidPublicKey: 'VAPID_PUBLIC' } };

const ANDROID_REG: Registered = { type: 'registered', provider: 'unifiedpush', endpoint: 'https://ntfy.example.org/upAAA', pubKey: 'PUB', auth: 'AUTH' };

function fakeNative(over: Partial<{ permission: PermissionState; asked: PermissionState; distributors: Distributor[]; saved: string | null; registration: Registered | null }> = {}) {
  const listeners = new Set<(e: PushEvent) => void>();
  const n = {
    permission: over.permission ?? 'granted',
    asked: over.asked ?? 'granted',
    distributors: over.distributors ?? [NTFY],
    saved: over.saved ?? null,
    registration: over.registration ?? null,
    registered: [] as (string | null)[],
    saves: [] as (string | null)[],
    unregisters: 0,
    requested: 0,
    getPermission: async () => n.permission,
    requestPermission: async () => {
      n.requested++;
      return (n.permission = n.asked);
    },
    getDistributors: () => n.distributors,
    getSavedDistributor: () => n.saved,
    saveDistributor: (id: string | null) => void (n.saves.push(id), (n.saved = id)),
    register: async (vapid: string | null) => void n.registered.push(vapid),
    getRegistration: () => n.registration,
    unregister: () => void n.unregisters++,
    subscribe: (fn: (e: PushEvent) => void) => (listeners.add(fn), () => void listeners.delete(fn)),
    emit: (e: PushEvent) => listeners.forEach((fn) => fn(e)),
    listeners,
  };
  return n satisfies NativePush & Record<string, unknown>;
}

function fakeServices(config: PushConfig | Error) {
  const devices = {
    config: jest.fn(async () => {
      if (config instanceof Error) throw config;
      return config;
    }),
    register: jest.fn(async (_r: PushRegistration) => {}),
    unregister: jest.fn(async (_ref: unknown) => {}),
  };
  return { devices, services: { devices } as unknown as Services };
}

function memoryStorage() {
  const values = new Map<string, string>();
  return {
    values,
    getItem: async (k: string) => values.get(k) ?? null,
    setItem: async (k: string, v: string) => void values.set(k, v),
    removeItem: async (k: string) => void values.delete(k),
  };
}

/** `start: false` leaves the manager not listening (the app starts it once, in the root layout; the helper does by default). */
function build(opts: { native?: ReturnType<typeof fakeNative> | null; config?: PushConfig | Error; on?: boolean; start?: boolean } = {}) {
  const native = opts.native === undefined ? fakeNative() : opts.native;
  const { devices, services } = fakeServices(opts.config ?? ANDROID_ON);
  const storage = memoryStorage();
  const onMessage = jest.fn();
  const manager = createPushManager({
    native: native as NativePush | null,
    services: () => services,
    notificationsOn: async () => opts.on ?? true,
    storage,
    onMessage,
  });
  if (opts.start !== false) manager.start();
  return { manager, native, devices, storage, onMessage };
}

const statusAfterSync = async (b: ReturnType<typeof build>): Promise<PushStatus> => (await b.manager.sync(), b.manager.status());

// ---- tests ----

describe('a build without the push module', () => {
  it('has no push, asks nobody, and leaves the app as it was', async () => {
    const b = build({ native: null });
    expect(await statusAfterSync(b)).toBe('unsupported');
    expect(b.devices.config).not.toHaveBeenCalled();
    expect(b.manager.distributors()).toEqual([]);
    await b.manager.unregister(); // signing out must still work
    expect(b.manager.start()).toEqual(expect.any(Function));
  });
});

describe('the Notifications switch', () => {
  it('off: unregisters this phone from the server and from the distributor', async () => {
    const b = build({ on: false });
    b.storage.values.set('uomi.push.registered', JSON.stringify({ endpoint: 'https://ntfy.example.org/upAAA' }));
    expect(await statusAfterSync(b)).toBe('off');
    expect(b.devices.unregister).toHaveBeenCalledWith({ endpoint: 'https://ntfy.example.org/upAAA' });
    expect(b.native!.unregisters).toBe(1);
    expect(b.storage.values.has('uomi.push.registered')).toBe(false);
    expect(b.devices.config).not.toHaveBeenCalled(); // nothing to ask a server that is not to be told
  });

  it('off for a phone that never registered: nothing is sent to the server', async () => {
    const b = build({ on: false });
    await b.manager.sync();
    expect(b.devices.unregister).not.toHaveBeenCalled();
  });
});

describe('when push cannot start', () => {
  it.each([
    ['the server is unreachable', new Error('offline'), 'error'],
    ['the server is older than push', new Error('not_found'), 'error'],
    ['the server has push switched off', { ...ANDROID_ON, enabled: false }, 'server-off'],
    ['the server has no Android keys', { ...ANDROID_ON, unifiedpush: { available: false, vapidPublicKey: null } }, 'server-off'],
    ['the server sends no public key', { ...ANDROID_ON, unifiedpush: { available: true, vapidPublicKey: null } }, 'server-off'],
  ] as [string, PushConfig | Error, PushStatus][])('%s', async (_name, config, expected) => {
    const b = build({ config });
    expect(await statusAfterSync(b)).toBe(expected);
    expect(b.native!.registered).toEqual([]);
    expect(b.native!.requested).toBe(0); // no permission prompt for a server that cannot send anything
  });

  it('the person refused the permission', async () => {
    const b = build({ native: fakeNative({ permission: 'undetermined', asked: 'denied' }) });
    expect(await statusAfterSync(b)).toBe('denied');
    expect(b.native!.requested).toBe(1);
    expect(b.native!.registered).toEqual([]);
  });

  it('a permission refused earlier is not asked again', async () => {
    const b = build({ native: fakeNative({ permission: 'denied' }) });
    expect(await statusAfterSync(b)).toBe('denied');
    expect(b.native!.requested).toBe(0);
  });
});

describe('choosing the app that delivers pushes', () => {
  it('with nothing installed it asks the person to install one', async () => {
    expect(await statusAfterSync(build({ native: fakeNative({ distributors: [] }) }))).toBe('needs-distributor');
  });

  it('with one installed it chooses it without asking, and registers with the server public key', async () => {
    const b = build({ native: fakeNative({ distributors: [NTFY] }) });
    expect(await statusAfterSync(b)).toBe('registering');
    expect(b.native!.saves).toEqual([NTFY.id]);
    expect(b.native!.registered).toEqual(['VAPID_PUBLIC']);
  });

  it('with two installed it asks which', async () => {
    const b = build({ native: fakeNative({ distributors: [NTFY, NEXTPUSH] }) });
    expect(await statusAfterSync(b)).toBe('needs-distributor');
    expect(b.native!.registered).toEqual([]);
    expect(b.manager.distributors().map((d) => d.id)).toEqual([NTFY.id, NEXTPUSH.id]);
  });

  it('never offers an app that needs Google', async () => {
    const b = build({ native: fakeNative({ distributors: [GOOGLE] }) });
    expect(b.manager.distributors()).toEqual([]);
    expect(await statusAfterSync(b)).toBe('needs-distributor');
    const mixed = build({ native: fakeNative({ distributors: [GOOGLE, NTFY] }) });
    expect(mixed.manager.distributors()).toEqual([NTFY]);
  });

  it('picking one saves it and registers', async () => {
    const b = build({ native: fakeNative({ distributors: [NTFY, NEXTPUSH] }) });
    await b.manager.chooseDistributor(NEXTPUSH.id);
    expect(b.native!.saves).toEqual([NEXTPUSH.id]);
    expect(b.native!.registered).toEqual(['VAPID_PUBLIC']);
  });

  it('a chosen app that is later removed asks again', async () => {
    const b = build({ native: fakeNative({ distributors: [NTFY], saved: NTFY.id }) });
    await b.manager.sync();
    b.native!.emit({ type: 'unregistered' });
    await new Promise((r) => setImmediate(r));
    expect(b.manager.status()).toBe('needs-distributor');
    expect(b.native!.unregisters).toBe(1);
  });
});

describe('telling the server about this phone', () => {
  it('the address the distributor reports goes to the server exactly as the server expects it', async () => {
    const b = build({ native: fakeNative({ saved: NTFY.id }) });
    await b.manager.sync();
    b.native!.emit(ANDROID_REG);
    await new Promise((r) => setImmediate(r));
    expect(b.devices.register).toHaveBeenCalledWith({ provider: 'unifiedpush', platform: 'android', endpoint: ANDROID_REG.endpoint, pubKey: 'PUB', auth: 'AUTH' });
    expect(b.manager.status()).toBe('active');
    expect(JSON.parse(b.storage.values.get('uomi.push.registered')!)).toEqual({ endpoint: ANDROID_REG.endpoint });
  });

  it('an address that arrived while the app was closed is sent at the next launch', async () => {
    const b = build({ native: fakeNative({ saved: NTFY.id, registration: ANDROID_REG }) });
    await b.manager.sync();
    expect(b.devices.register).toHaveBeenCalledTimes(1);
    expect(b.manager.status()).toBe('active');
    expect(b.native!.registered).toEqual(['VAPID_PUBLIC']); // and the distributor is asked again, as its docs say to
  });

  it('a server that cannot be reached is not final: status error, nothing thrown, nothing remembered', async () => {
    const b = build({ native: fakeNative({ saved: NTFY.id, registration: ANDROID_REG }) });
    b.devices.register.mockRejectedValue(new Error('offline'));
    await expect(b.manager.sync()).resolves.toBeUndefined();
    expect(b.manager.status()).toBe('error');
    expect(b.storage.values.has('uomi.push.registered')).toBe(false);
  });

  it('a failed registration with the distributor is shown as an error', async () => {
    const b = build({ native: fakeNative({ saved: NTFY.id }) });
    await b.manager.sync();
    b.native!.emit({ type: 'registrationFailed', reason: 'NETWORK' });
    await new Promise((r) => setImmediate(r));
    expect(b.manager.status()).toBe('error');
  });

  it('two syncs at once do one run', async () => {
    const b = build({ native: fakeNative({ saved: NTFY.id }) });
    await Promise.all([b.manager.sync(), b.manager.sync(), b.manager.sync()]);
    expect(b.devices.config).toHaveBeenCalledTimes(1);
  });
});

describe('signing out', () => {
  it('removes this phone on the server first, then from the distributor, and forgets it', async () => {
    const b = build({ native: fakeNative({ saved: NTFY.id }) });
    await b.manager.sync();
    b.native!.emit(ANDROID_REG);
    await new Promise((r) => setImmediate(r));
    const order: string[] = [];
    b.devices.unregister.mockImplementation(async () => void order.push('server'));
    const nativeUnregister = b.native!.unregister;
    b.native!.unregister = () => (order.push('native'), nativeUnregister());
    await b.manager.unregister();
    expect(order).toEqual(['server', 'native']);
    expect(b.devices.unregister).toHaveBeenCalledWith({ endpoint: ANDROID_REG.endpoint });
    expect(b.storage.values.has('uomi.push.registered')).toBe(false);
  });

  it('still signs out when the server cannot be told', async () => {
    const b = build({ native: fakeNative({ registration: ANDROID_REG }) });
    b.devices.unregister.mockRejectedValue(new Error('offline'));
    await expect(b.manager.unregister()).resolves.toBeUndefined();
    expect(b.native!.unregisters).toBe(1);
  });

  it('finds the phone from the native side when nothing was stored', async () => {
    const b = build({ native: fakeNative({ registration: ANDROID_REG }) });
    await b.manager.unregister();
    expect(b.devices.unregister).toHaveBeenCalledWith({ endpoint: ANDROID_REG.endpoint });
  });
});

describe('what an arriving push does', () => {
  it('a push that arrives while the app is open refreshes the lists', async () => {
    const b = build();
    await b.manager.handleEvent({ type: 'message' });
    expect(b.onMessage).toHaveBeenCalledTimes(1);
  });

  it('starting listens to the native side, and stopping unsubscribes', () => {
    const b = build({ start: false });
    const stop = b.manager.start();
    expect(b.native!.listeners.size).toBe(1);
    stop();
    expect(b.native!.listeners.size).toBe(0);
  });
});

describe('the status', () => {
  it('tells its watchers once per change, and stops when they leave', async () => {
    const b = build({ native: fakeNative({ saved: NTFY.id }) });
    const seen: PushStatus[] = [];
    const leave = b.manager.subscribe(() => seen.push(b.manager.status()));
    await b.manager.sync();
    expect(seen).toEqual(['registering']);
    leave();
    b.native!.emit(ANDROID_REG);
    await new Promise((r) => setImmediate(r));
    expect(seen).toEqual(['registering']);
  });
});
