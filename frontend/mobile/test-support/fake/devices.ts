import type { Services } from '../../src/services/types';

/** What the screens did with push registration, for tests to read. Cleared with `resetFakeDevices`. */
export const fakeDeviceCalls: { config: number; registered: unknown[]; unregistered: unknown[] } = { config: 0, registered: [], unregistered: [] };
export const resetFakeDevices = () => {
  fakeDeviceCalls.config = 0;
  fakeDeviceCalls.registered = [];
  fakeDeviceCalls.unregistered = [];
};

/** TEST ONLY. A server with push switched off: nothing registers, and every call is remembered. */
export function makeDevices(): Services['devices'] {
  return {
    async config() {
      fakeDeviceCalls.config++;
      return { enabled: false, unifiedpush: { available: false, vapidPublicKey: null } };
    },
    async register(r) {
      fakeDeviceCalls.registered.push(r);
    },
    async unregister(ref) {
      fakeDeviceCalls.unregistered.push(ref);
    },
  };
}
