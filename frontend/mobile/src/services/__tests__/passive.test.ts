import { AppError } from '../errors';
import { createServerServices } from '../server';
import { PASSIVE_HEADER } from '../server/http';
import type { StoredTokens, TokenStore } from '../server/tokens';

jest.mock('expo-secure-store', () => ({ getItemAsync: jest.fn(), setItemAsync: jest.fn(), deleteItemAsync: jest.fn() }));

const BASE = 'http://10.0.0.5:8000';
const NOW = 1_800_000_000_000;
const LONG_AGO = NOW - 400_000; // the person last did something 400 s ago
const ME = { username: 'kabir.r', name: 'Kabir Rao', email: 'kabir.r@example.com', phone: '+919000000001' };

type Call = { method: string; path: string; headers: Record<string, string> };
type Reply = { status?: number; body?: unknown };

function make(reply: (c: Call) => Reply) {
  const store = { value: { access: 'access-1', refresh: 'refresh-1', lastRequestAt: LONG_AGO, idleSeconds: 600 } as StoredTokens | null, writes: 0 };
  const tokenStore: TokenStore = {
    get: async () => store.value,
    set: async (t) => void ((store.value = t), store.writes++),
    clear: async () => void (store.value = null),
  };
  const calls: Call[] = [];
  const fetchImpl = (async (url: string, init: RequestInit = {}) => {
    const call = { method: init.method ?? 'GET', path: url.replace(BASE, ''), headers: (init.headers ?? {}) as Record<string, string> };
    calls.push(call);
    const { status = 200, body } = reply(call);
    return { status, ok: status >= 200 && status < 300, text: async () => (body === undefined ? '' : JSON.stringify(body)) };
  }) as unknown as typeof fetch;
  const onActivity = jest.fn();
  const onSignedOut = jest.fn();
  const services = createServerServices({ baseUrl: BASE, tokenStore, fetchImpl, now: () => NOW, onActivity, onSignedOut });
  return { services, calls, store, onActivity, onSignedOut };
}

const reply = (c: Call): Reply => {
  if (c.path === '/users/me') return { body: ME };
  if (c.path.startsWith('/notifications?')) return { body: { items: [], next_before: null, unread_count: 0 } };
  if (c.path === '/notifications/unread-count') return { body: { unread_count: 3 } };
  return { status: 404, body: { detail: { code: 'not_found', message: 'no' } } };
};
const unread = (c: Call) => c.path === '/notifications/unread-count';

describe('a background poll is not the person doing something', () => {
  it('tells the server so, and does not restart the idle clock or rewrite the saved sign-in', async () => {
    const t = make(reply);
    expect(await t.services.notifications.unreadCount({ passive: true })).toBe(3);
    expect(t.calls.find(unread)!.headers[PASSIVE_HEADER]).toBe('1');
    expect(t.onActivity).not.toHaveBeenCalled(); // the idle timer in the app is left alone
    expect(t.store.value!.lastRequestAt).toBe(LONG_AGO); // and so is the clock saved for the next launch
    expect(t.store.writes).toBe(0);
  });

  it('the list is passive too', async () => {
    const t = make(reply);
    await t.services.notifications.list({ passive: true });
    expect(t.calls.find((c) => c.path.startsWith('/notifications?'))!.headers[PASSIVE_HEADER]).toBe('1');
    expect(t.onActivity).not.toHaveBeenCalled();
  });

  it('an ordinary read still counts, exactly as before', async () => {
    const t = make(reply);
    await t.services.notifications.unreadCount();
    expect(t.calls.find(unread)!.headers[PASSIVE_HEADER]).toBeUndefined();
    expect(t.onActivity).toHaveBeenCalledTimes(1);
    expect(t.store.value!.lastRequestAt).toBe(NOW);
  });

  it('many polls in a row still leave the idle clock where the last real action left it', async () => {
    const t = make(reply);
    for (let n = 0; n < 20; n++) await t.services.notifications.unreadCount({ passive: true });
    expect(t.onActivity).not.toHaveBeenCalled();
    expect(t.store.value!.lastRequestAt).toBe(LONG_AGO);
  });
});

describe('an expired sign-in', () => {
  const expired = (c: Call): Reply =>
    c.path === '/auth/refresh' ? { body: { access_token: 'access-2', refresh_token: 'refresh-2', expires_in: 900, idle_timeout_seconds: 600 } } :
    c.headers.Authorization === 'Bearer access-1' && !c.path.startsWith('/users/me') ? { status: 401, body: { detail: { code: 'token_expired', message: 'Access token expired.' } } } : reply(c);

  it('is not renewed by a poll (renewing counts as activity): the poll is skipped, nothing is signed out', async () => {
    const t = make(expired);
    await expect(t.services.notifications.unreadCount({ passive: true })).rejects.toMatchObject({ code: 'passive_skipped' });
    expect(t.calls.some((c) => c.path === '/auth/refresh')).toBe(false);
    expect(t.onSignedOut).not.toHaveBeenCalled();
    expect(t.store.value).toMatchObject({ access: 'access-1', refresh: 'refresh-1', lastRequestAt: LONG_AGO });
    expect((await t.services.notifications.unreadCount({ passive: true }).catch((e) => e)) instanceof AppError).toBe(true);
  });

  it('is still renewed by the person’s next real request', async () => {
    const t = make(expired);
    await t.services.notifications.unreadCount({ passive: true }).catch(() => {});
    expect(await t.services.notifications.unreadCount()).toBe(3); // refresh, then the retry succeeds
    expect(t.calls.filter((c) => c.path === '/auth/refresh')).toHaveLength(1);
    expect(t.store.value).toMatchObject({ access: 'access-2', refresh: 'refresh-2' });
    expect(t.onActivity).toHaveBeenCalled();
  });
});

describe('a session the server has ended', () => {
  it('signs the person out when a poll finds it idle: polling does not hide an idle phone from the server', async () => {
    const t = make((c) =>
      unread(c)
        ? { status: 401, body: { detail: { code: 'session_expired', message: 'You were signed out after 30 minutes of inactivity.' } } }
        : reply(c),
    );
    await expect(t.services.notifications.unreadCount({ passive: true })).rejects.toMatchObject({ code: 'session_expired' });
    expect(t.onSignedOut).toHaveBeenCalledWith('You were signed out after 30 minutes of inactivity.');
    expect(t.store.value).toBeNull(); // the saved sign-in is gone
  });
});
