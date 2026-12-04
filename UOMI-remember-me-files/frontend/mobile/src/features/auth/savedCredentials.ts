import AsyncStorage from '@react-native-async-storage/async-storage';
import * as SecureStore from 'expo-secure-store';
import { Platform } from 'react-native';
import { z } from 'zod';

const KEY = 'uomi.saved.credentials.v1';
const SavedSchema = z.object({ username: z.string(), password: z.string() });
export type SavedCredentials = z.infer<typeof SavedSchema>;

const parse = (raw: string | null): SavedCredentials | null => {
  if (!raw) return null;
  try {
    const parsed = SavedSchema.safeParse(JSON.parse(raw));
    return parsed.success ? parsed.data : null;
  } catch {
    return null; // corrupt value: no saved password
  }
};

/**
 * Remembered sign-in details. SecureStore is the Android keystore / iOS keychain: never AsyncStorage for a password.
 * AsyncStorage is used only in the browser preview, where SecureStore has no implementation (same as tokens.ts).
 */
export const savedCredentials = {
  /** Native keystore reads synchronously, so Sign In can prefill its fields on the first render. */
  readSync(): SavedCredentials | null {
    if (Platform.OS === 'web') return null;
    try {
      return parse(SecureStore.getItem(KEY));
    } catch {
      return null; // no keystore on this platform (or a test without the native module): just show an empty form
    }
  },

  async read(): Promise<SavedCredentials | null> {
    return Platform.OS === 'web' ? parse(await AsyncStorage.getItem(KEY)) : this.readSync();
  },

  async save(value: SavedCredentials): Promise<void> {
    const raw = JSON.stringify(value);
    await (Platform.OS === 'web' ? AsyncStorage.setItem(KEY, raw) : SecureStore.setItemAsync(KEY, raw));
  },

  async clear(): Promise<void> {
    await (Platform.OS === 'web' ? AsyncStorage.removeItem(KEY) : SecureStore.deleteItemAsync(KEY));
  },
};
