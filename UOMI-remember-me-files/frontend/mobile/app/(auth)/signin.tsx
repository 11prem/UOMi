import { useEffect } from 'react';
import { Platform, Text, View } from 'react-native';
import { router, useLocalSearchParams } from 'expo-router';
import { zodResolver } from '@hookform/resolvers/zod';
import { useForm } from 'react-hook-form';
import { FormInput } from '../../src/features/auth/FormInput';
import { savedCredentials } from '../../src/features/auth/savedCredentials';
import { signInSchema, type SignInInput } from '../../src/features/auth/schemas';
import { AppError } from '../../src/services/errors';
import { useServices } from '../../src/services/useServices';
import { useSession } from '../../src/state/session';
import { useTheme } from '../../src/theme/ThemeProvider';
import { AppBar } from '../../src/ui/AppBar';
import { Button } from '../../src/ui/Button';
import { Screen } from '../../src/ui/Screen';
import { Switch } from '../../src/ui/Switch';

/** The copy specs § 4.4 requires, whatever wording the server sends; other failures show the service's own message. */
function signInProblem(e: unknown): string {
  if (!(e instanceof AppError)) return 'Something went wrong';
  if (e.code === 'invalid_credentials') return 'Username or password is incorrect';
  // "Too many attempts — try again in N minutes", N from `retry_after_seconds`
  const seconds = Number(e.extra?.retry_after_seconds);
  if (e.code !== 'too_many_attempts' || !(seconds > 0)) return e.message;
  const minutes = Math.ceil(seconds / 60);
  return `Too many attempts — try again in ${minutes} ${minutes === 1 ? 'minute' : 'minutes'}`;
}

export default function SignIn() {
  const { colors, type, space } = useTheme();
  const services = useServices();
  const { username: fromReset } = useLocalSearchParams<{ username?: string }>();
  // Native keystore reads are synchronous, so saved details are in the fields on the first render — no flicker.
  // "Remember me" starts on: the usual case is that the user wants UOMi to fill the details in every time.
  // Coming from a reset wins: username only, password blank, remembering off (the old password no longer works).
  const initial = Platform.OS === 'web' ? null : savedCredentials.readSync();
  const form = useForm<SignInInput>({
    resolver: zodResolver(signInSchema),
    mode: 'onTouched',
    defaultValues: {
      username: fromReset ?? initial?.username ?? '',
      password: fromReset ? '' : (initial?.password ?? ''),
      remember: fromReset ? false : true,
    },
  });

  // The reset flow may put its username into the route params after this screen first mounts. Whenever it arrives,
  // win over a saved password: prefill only the username and leave the password blank for the new one.
  useEffect(() => {
    if (!fromReset) return;
    form.setValue('username', fromReset);
    form.setValue('password', '');
    form.setValue('remember', false);
  }, [fromReset, form]);

  // The web preview has no keystore: AsyncStorage reads are async, so fill once the read resolves. Never overwrite
  // anything the user has already typed, and leave the reset flow's username/password choice alone.
  useEffect(() => {
    if (Platform.OS !== 'web' || fromReset) return;
    let live = true;
    void savedCredentials.read().then((saved) => {
      if (!live || form.formState.isDirty) return;
      form.setValue('username', saved?.username ?? '');
      form.setValue('password', saved?.password ?? '');
    });
    return () => {
      live = false;
    };
  }, [fromReset, form]);

  const submit = form.handleSubmit(async ({ username, password, remember }) => {
    try {
      const user = await services.auth.signIn(username, password);
      // "Remember me" on (the default) saves the details for next time; switching it off forgets them.
      // Best effort: a storage failure must not undo a successful sign-in.
      await (remember ? savedCredentials.save({ username: username.trim(), password }) : savedCredentials.clear()).catch(() => {});
      useSession.getState().signedIn(user); // the gate moves to Home by itself
    } catch (e) {
      // A saved password that no longer works must not trap the user in a retry loop.
      if (e instanceof AppError && e.code === 'invalid_credentials') {
        await savedCredentials.clear().catch(() => {});
        form.setValue('password', '');
      }
      // One message for both fields, so it never says which was wrong (specs § 4.4)
      form.setError('password', { message: signInProblem(e) }, { shouldFocus: true });
    }
  });

  return (
    <Screen header={<AppBar title="Sign in" />}>
      <View style={{ paddingTop: space.s2, gap: space.s4 }}>
        <FormInput
          form={form}
          name="username"
          label="Username"
          autoComplete="username"
          textContentType="username"
          autoCapitalize="none"
          autoCorrect={false}
          spellCheck={false}
        />
        <FormInput form={form} name="password" password label="Password" autoComplete="current-password" textContentType="password" />
        <View style={{ flexDirection: 'row', alignItems: 'center', gap: space.s2 }}>
          <Switch
            value={form.watch('remember')}
            onValueChange={(v) => {
              form.setValue('remember', v);
              if (!v) void savedCredentials.clear().catch(() => {}); // forgetting starts the moment the switch goes off
            }}
            label="Remember me"
          />
          <Text style={[type.label, { color: colors.ink2 }]}>Remember me</Text>
        </View>
        <Button variant="text" label="Forgot password?" onPress={() => router.push('/forgot')} />
        <Button label="Sign in" onPress={submit} busy={form.formState.isSubmitting} />
        <View style={{ flexDirection: 'row', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'center' }}>
          <Text style={[type.label, { color: colors.ink2 }]}>New here?</Text>
          <Button variant="text" label="Create an account" onPress={() => router.replace('/signup')} />
        </View>
      </View>
    </Screen>
  );
}
