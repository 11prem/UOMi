import { requireOptionalNativeModule } from 'expo';
import { PermissionsAndroid, Platform } from 'react-native';
import { loadNativePush } from '../nativePush';

jest.mock('expo', () => ({ requireOptionalNativeModule: jest.fn() }));

const requireModule = requireOptionalNativeModule as jest.Mock;
const original = { os: Platform.OS, version: Platform.Version };

function raw(extra: Record<string, unknown> = {}) {
  const remove = jest.fn();
  return {
    remove,
    module: {
      getDistributors: jest.fn(() => []),
      getSavedDistributor: jest.fn(() => null),
      saveDistributor: jest.fn(),
      register: jest.fn(async () => {}),
      getRegistration: jest.fn(() => null),
      unregister: jest.fn(),
      addListener: jest.fn(() => ({ remove })),
      ...extra,
    },
  };
}

/** React Native defines OS and Version as getters, so a plain assignment would silently do nothing. */
function platform(os: string, version: number | string = 34) {
  Object.defineProperty(Platform, 'OS', { get: () => os, configurable: true });
  Object.defineProperty(Platform, 'Version', { get: () => version, configurable: true });
}

afterEach(() => {
  platform(original.os, original.version);
  requireModule.mockReset();
  jest.restoreAllMocks();
});

describe('loadNativePush', () => {
  it('is null when this build has no push module (Expo Go, an older build)', () => {
    platform('android');
    requireModule.mockReturnValue(null);
    expect(loadNativePush()).toBeNull();
  });

  it('is null on anything but Android, and when the native runtime itself is missing', () => {
    for (const os of ['web', 'ios']) {
      platform(os);
      requireModule.mockReturnValue(raw().module);
      expect(loadNativePush()).toBeNull();
    }
    platform('android');
    requireModule.mockImplementation(() => {
      throw new Error('no native runtime');
    });
    expect(loadNativePush()).toBeNull();
  });

  it('passes events on and stops listening when asked', () => {
    platform('android');
    const { module, remove } = raw();
    requireModule.mockReturnValue(module);
    const listener = jest.fn();
    const stop = loadNativePush()!.subscribe(listener);
    expect(module.addListener).toHaveBeenCalledWith('push', listener);
    stop();
    expect(remove).toHaveBeenCalledTimes(1);
  });
});

describe('Android permission (Android 13 and later ask at run time)', () => {
  it('before Android 13 there is nothing to ask', async () => {
    platform('android', 32);
    requireModule.mockReturnValue(raw().module);
    const check = jest.spyOn(PermissionsAndroid, 'check');
    const native = loadNativePush()!;
    expect(await native.getPermission()).toBe('granted');
    expect(await native.requestPermission()).toBe('granted');
    expect(check).not.toHaveBeenCalled();
  });

  it('from Android 13: granted is granted, anything else is still to be asked', async () => {
    platform('android', 34);
    requireModule.mockReturnValue(raw().module);
    const check = jest.spyOn(PermissionsAndroid, 'check');
    const native = loadNativePush()!;
    check.mockResolvedValueOnce(true);
    expect(await native.getPermission()).toBe('granted');
    check.mockResolvedValueOnce(false);
    expect(await native.getPermission()).toBe('undetermined');
  });

  it.each([
    ['granted', 'granted'],
    ['denied', 'denied'],
    ['never_ask_again', 'denied'],
  ])('asking: the phone says %s, the app hears %s', async (answer, expected) => {
    platform('android', 35);
    requireModule.mockReturnValue(raw().module);
    jest.spyOn(PermissionsAndroid, 'request').mockResolvedValue(answer as never);
    expect(await loadNativePush()!.requestPermission()).toBe(expected);
  });
});
