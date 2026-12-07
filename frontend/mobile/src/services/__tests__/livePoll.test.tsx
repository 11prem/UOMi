import { useEffect } from 'react';
import { AppState } from 'react-native';
import { QueryClient, QueryClientProvider, QueryObserver, useQuery } from '@tanstack/react-query';
import { act, render } from '@testing-library/react-native';
import type { User } from '../../domain/types';
import { currentServices } from '../../state/session';
import { lastActivityAt, markActivity } from '../../state/activity';
import { useIdleSignOut } from '../../state/idle';
import { useSession } from '../../state/session';
import { AppError } from '../errors';
import { refreshPassively, useLivePoll } from '../livePoll';
import { LIVE_REFRESH_MS, qk, queryClient } from '../queries';
import { defaultTokenStore } from '../server/tokens';
import type { Services } from '../types';

jest.mock('expo-secure-store', () => {
  const values = new Map<string, string>();
  return {
    getItemAsync: jest.fn(async (k: string) => values.get(k) ?? null),
    setItemAsync: jest.fn(async (k: string, v: string) => void values.set(k, v)),
    deleteItemAsync: jest.fn(async (k: string) => void values.delete(k)),
  };
});

const KABIR: User = { id: 'kabir.r', username: 'kabir.r', name: 'Kabir Rao', email: 'kabir.r@example.com' } as User;

describe('refreshPassively', () => {
  function setup(over: Partial<Services['notifications']> = {}) {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } }); // no cleanup timers left running
    const notifications = {
      unreadCount: jest.fn(async (_o?: unknown) => 7),
      list: jest.fn(async (_o?: unknown) => [{ id: '1' }]),
      ...over,
    };
    const services = { notifications } as unknown as Services;
    const watch = (key: readonly unknown[], initial: unknown) => {
      client.setQueryData(key, initial);
      const observer = new QueryObserver(client, { queryKey: key, queryFn: async () => initial, enabled: false });
      return observer.subscribe(() => {}); // a mounted screen
    };
    return { client, services, notifications, watch };
  }

  it('reads what a mounted screen shows, passively, and puts it in the cache', async () => {
    const t = setup();
    t.watch(qk.unread, 0);
    t.watch(qk.notifications, []);
    await refreshPassively(t.client, t.services);
    expect(t.notifications.unreadCount).toHaveBeenCalledWith({ passive: true });
    expect(t.notifications.list).toHaveBeenCalledWith({ passive: true });
    expect(t.client.getQueryData(qk.unread)).toBe(7);
    expect(t.client.getQueryData(qk.notifications)).toEqual([{ id: '1' }]);
  });

  it('reads nothing for a screen that is not mounted', async () => {
    const t = setup();
    t.watch(qk.unread, 0); // only the badge is on screen
    await refreshPassively(t.client, t.services);
    expect(t.notifications.unreadCount).toHaveBeenCalledTimes(1);
    expect(t.notifications.list).not.toHaveBeenCalled();
    const gone = setup();
    gone.watch(qk.unread, 0)(); // the screen unmounted
    await refreshPassively(gone.client, gone.services);
    expect(gone.notifications.unreadCount).not.toHaveBeenCalled();
  });

  it('the list key is not confused with the badge key that starts with it', async () => {
    const t = setup();
    t.watch(qk.unread, 0); // ['notifications', 'unread'] is under ['notifications'], but a different query
    await refreshPassively(t.client, t.services);
    expect(t.notifications.list).not.toHaveBeenCalled();
  });

  it('a skipped poll (sign-in needs renewing) changes nothing and shows no error', async () => {
    const t = setup({ unreadCount: jest.fn(async () => Promise.reject(new AppError('passive_skipped', 'skipped'))) });
    t.watch(qk.unread, 4);
    await refreshPassively(t.client, t.services);
    expect(t.client.getQueryData(qk.unread)).toBe(4);
    expect(t.client.getQueryState(qk.unread)?.status).toBe('success'); // not an error screen
  });

  it('a failed poll (offline) keeps what is on screen and does not throw', async () => {
    const t = setup({ list: jest.fn(async () => Promise.reject(new AppError('network', 'Can’t reach the server'))) });
    t.watch(qk.notifications, [{ id: 'old' }]);
    await expect(refreshPassively(t.client, t.services)).resolves.toBeUndefined();
    expect(t.client.getQueryData(qk.notifications)).toEqual([{ id: 'old' }]);
    expect(t.client.getQueryState(qk.notifications)?.status).toBe('success');
  });
});

// ---- the whole point: an open app that keeps polling is still signed out when idle ----

describe('idle sign-out with polling on (the real session, idle timer and HTTP layer; only the network is faked)', () => {
  const NOW = 1_800_000_000_000;
  const realFetch = global.fetch;
  let calls: { url: string; passive: boolean }[];
  let serverNumber = 0;

  beforeEach(async () => {
    // queueMicrotask and nextTick stay real: React flushes through them, and Jest's fake versions can spin for ever once a sign-out
    // clears an interval (found by profiling; a bare setInterval with none of this app's code did the same).
    jest.useFakeTimers({ now: NOW, doNotFake: ['queueMicrotask', 'nextTick'] });
    queryClient.clear();
    Object.defineProperty(AppState, 'currentState', { get: () => 'active', configurable: true });
    calls = [];
    global.fetch = jest.fn(async (url: string, init: RequestInit = {}) => {
      calls.push({ url, passive: (init.headers as Record<string, string>)?.['X-UOMi-Passive'] === '1' });
      const body = url.includes('unread-count') ? { unread_count: 1 } : url.includes('/users/me') ? { username: 'kabir.r', name: 'Kabir Rao' } : {};
      return { status: 200, ok: true, text: async () => JSON.stringify(body) };
    }) as never;
    // The app keeps one service instance per server URL (with its own sign-in state in memory), so each test uses its own URL.
    useSession.setState({ serverUrl: `http://server-${++serverNumber}`, user: KABIR });
    await defaultTokenStore().set({ access: 'a', refresh: 'r', lastRequestAt: NOW, idleSeconds: 600 });
    markActivity(); // the person's last real action: now
  });

  afterEach(async () => {
    await act(async () => void useSession.setState({ user: null }));
    queryClient.clear();
    global.fetch = realFetch;
    jest.useRealTimers();
  });

  const wrap = (child: React.ReactElement) => <QueryClientProvider client={queryClient}>{child}</QueryClientProvider>;

  it('signs the person out at the idle limit even though the app polled every 30 seconds the whole time', async () => {
    function OpenScreen() {
      useIdleSignOut();
      useLivePoll();
      useQuery({ queryKey: qk.unread, queryFn: () => currentServices().notifications.unreadCount() }); // the bell badge on screen
      return null;
    }
    await render(wrap(<OpenScreen />));
    await act(async () => void (await jest.advanceTimersByTimeAsync(0))); // the badge's first load: a real request, at the start
    const startedAt = lastActivityAt();

    await act(async () => void (await jest.advanceTimersByTimeAsync(5 * 60_000))); // five quiet minutes
    const polls = calls.filter((c) => c.url.includes('unread-count') && c.passive);
    expect(polls.length).toBeGreaterThanOrEqual(9); // it IS polling, about every 30 seconds
    expect(lastActivityAt()).toBe(startedAt); // and not one poll counted as the person doing something
    expect(useSession.getState().user).not.toBeNull(); // still inside the limit

    await act(async () => void (await jest.advanceTimersByTimeAsync(5 * 60_000))); // ten minutes in all: past the 570 s limit
    expect(useSession.getState().user).toBeNull(); // signed out, with polling on all along
    const pollsAtSignOut = calls.length;
    await act(async () => void (await jest.advanceTimersByTimeAsync(2 * LIVE_REFRESH_MS)));
    expect(calls.filter((c) => c.url.includes('unread-count')).length).toBe(calls.slice(0, pollsAtSignOut).filter((c) => c.url.includes('unread-count')).length); // and polling stopped with it
  });

  it('CONTROL: the same polling as ordinary requests would have kept the person signed in for ever (the bug that was fixed)', async () => {
    function OldBehaviour() {
      useIdleSignOut();
      useEffect(() => {
        const timer = setInterval(() => void currentServices().notifications.unreadCount(), LIVE_REFRESH_MS); // no `passive`
        return () => clearInterval(timer);
      }, []);
      return null;
    }
    await render(wrap(<OldBehaviour />));
    await act(async () => void (await jest.advanceTimersByTimeAsync(20 * 60_000))); // twenty quiet minutes: twice the limit
    expect(useSession.getState().user).not.toBeNull(); // never signed out: every poll restarted the idle clock
  });

  it('a real action restarts the idle clock as before', async () => {
    function Screen() {
      useIdleSignOut();
      useLivePoll();
      useQuery({ queryKey: qk.unread, queryFn: () => currentServices().notifications.unreadCount() });
      return null;
    }
    await render(wrap(<Screen />));
    await act(async () => void (await jest.advanceTimersByTimeAsync(500_000)));
    await act(async () => void (await currentServices().notifications.markAllRead())); // the person taps something
    await act(async () => void (await jest.advanceTimersByTimeAsync(500_000))); // 1000 s since the start, but only 500 s since the tap
    expect(useSession.getState().user).not.toBeNull();
    await act(async () => void (await jest.advanceTimersByTimeAsync(200_000)));
    expect(useSession.getState().user).toBeNull(); // and then it ends
  });
});
