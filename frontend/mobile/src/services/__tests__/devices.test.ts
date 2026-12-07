import { createServerServices } from '../server';
import type { StoredTokens, TokenStore } from '../server/tokens';

jest.mock('expo-secure-store', () => ({ getItemAsync: jest.fn(), setItemAsync: jest.fn(), deleteItemAsync: jest.fn() }));

const BASE = 'http://10.0.0.5:8000';
const NOW = 1_800_000_000_000;
const tokens: StoredTokens = { access: 'access-1', refresh: 'refresh-1', lastRequestAt: NOW, idleSeconds: 600 };
const store: TokenStore = { get: async () => tokens, set: async () => {}, clear: async () => {} };

type Call = { method: string; path: string; headers: Record<string, string>; body?: unknown };

function make(reply: (c: Call) => { status?: number; body?: unknown }) {
  const calls: Call[] = [];
  const fetchImpl = (async (url: string, init: RequestInit = {}) => {
    const call: Call = {
      method: init.method ?? 'GET',
      path: url.replace(BASE, ''),
      headers: (init.headers ?? {}) as Record<string, string>,
      body: init.body ? JSON.parse(init.body as string) : undefined,
    };
    calls.push(call);
    const { status = 200, body } = reply(call);
    return { status, ok: status >= 200 && status < 300, text: async () => (body === undefined ? '' : JSON.stringify(body)) };
  }) as unknown as typeof fetch;
  const services = createServerServices({ baseUrl: BASE, tokenStore: store, fetchImpl, now: () => NOW, onSignedOut: jest.fn() });
  return { services, calls };
}

describe('the push registration calls', () => {
  it('config: reads the server answer into the app shape', async () => {
    const { services, calls } = make(() => ({
      body: { enabled: true, unifiedpush: { available: true, vapid_public_key: 'KEY' } },
    }));
    expect(await services.devices.config()).toEqual({ enabled: true, unifiedpush: { available: true, vapidPublicKey: 'KEY' } });
    expect(calls[0]).toMatchObject({ method: 'GET', path: '/notifications/push-config' });
    expect(calls[0].headers.Authorization).toBe('Bearer access-1');
  });

  it('register: PUT with the endpoint and the two keys, in the names the server uses', async () => {
    const { services, calls } = make(() => ({ status: 204 }));
    await services.devices.register({ provider: 'unifiedpush', platform: 'android', endpoint: 'https://ntfy.example.org/upA', pubKey: 'PUB', auth: 'AUTH' });
    expect(calls[0]).toMatchObject({
      method: 'PUT',
      path: '/users/me/devices',
      body: { platform: 'android', provider: 'unifiedpush', endpoint: 'https://ntfy.example.org/upA', pub_key: 'PUB', auth: 'AUTH' },
    });
  });

  it('unregister: DELETE naming the phone by its endpoint', async () => {
    const { services, calls } = make(() => ({ status: 204 }));
    await services.devices.unregister({ endpoint: 'https://ntfy.example.org/upA' });
    expect(calls.map((c) => [c.method, c.path, c.body])).toEqual([['DELETE', '/users/me/devices', { endpoint: 'https://ntfy.example.org/upA' }]]);
  });

  it('a server from before push existed: config fails with an error the manager treats as "not available"', async () => {
    const { services } = make(() => ({ status: 404, body: { detail: { code: 'not_found', message: 'Not found.' } } }));
    await expect(services.devices.config()).rejects.toMatchObject({ code: 'not_found' });
  });

  it('a refused registration is an error the caller can see', async () => {
    const { services } = make(() => ({ status: 422, body: { detail: { code: 'validation_error', message: 'Some fields are invalid.' } } }));
    await expect(services.devices.register({ provider: 'unifiedpush', platform: 'android', endpoint: 'http://x', pubKey: 'p', auth: 'a' })).rejects.toMatchObject({ code: 'validation_error' });
  });
});
