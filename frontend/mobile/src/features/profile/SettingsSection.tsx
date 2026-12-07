import type { ReactNode } from 'react';
import { Text, View } from 'react-native';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { CURRENCY_INFO } from '../../domain/money';
import { CURRENCIES, type Currency, type Preferences } from '../../domain/types';
import { pushManager, usePushStatus, type PushStatus } from '../../services/notifications';
import { qk } from '../../services/queries';
import { useServices } from '../../services/useServices';
import { useTheme, type ThemePreference } from '../../theme/ThemeProvider';
import { fonts } from '../../theme/type';
import { size } from '../../ui/metrics';
import { isNotOnServer } from '../../ui/NotOnServer';
import { Rows } from '../../ui/Rows';
import { Segmented } from '../../ui/Segmented';
import { SpaceIcon } from '../../ui/SpaceIcon';
import { Switch } from '../../ui/Switch';
import { toast } from '../../ui/Toast';
import { Select } from './Select';

/** app.css: the theme segmented control in its row is 132 px wide. */
const THEME_WIDTH = 132;

const THEME_CAPTION: Record<ThemePreference, string> = { system: 'Following your phone', light: 'Light', dark: 'Dark' };

function Row({ tile, title, sub, children }: { tile: ReactNode; title: string; sub: string; children: ReactNode }) {
  const { colors, type, space } = useTheme();
  return (
    <View style={{ flexDirection: 'row', alignItems: 'center', gap: space.s3, minHeight: size.row, padding: space.s3 }}>
      {tile}
      <View style={{ flex: 1, minWidth: 0 }}>
        <Text style={[type.body, { color: colors.ink }]}>{title}</Text>
        <Text style={[type.label, { color: colors.ink2 }]}>{sub}</Text>
      </View>
      {children}
    </View>
  );
}

/** The 40 px tile that carries the currency symbol where other rows carry an icon (`.space-ico`). */
function SymbolTile({ symbol }: { symbol: string }) {
  const { colors, type, radius } = useTheme();
  return (
    <View
      accessibilityElementsHidden
      importantForAccessibility="no-hide-descendants"
      style={{ width: size.spaceIcon, height: size.spaceIcon, borderRadius: radius.sheet, alignItems: 'center', justifyContent: 'center', backgroundColor: colors.carbonWash }}
    >
      <Text maxFontSizeMultiplier={1.2} style={[type.label, { fontFamily: fonts.textBold, color: colors.carbon }]} numberOfLines={1}>
        {symbol}
      </Text>
    </View>
  );
}

/** What the push row says under its title. People also learn what to install when nothing is installed yet. */
function pushCaption(status: PushStatus, deliveredBy: string | undefined, installed: number): string {
  switch (status) {
    case 'server-off':
      return 'Not available on this server yet';
    case 'denied':
      return 'Allow notifications for UOMi in your phone’s settings';
    case 'needs-distributor':
      return installed > 0 ? 'Choose the app that delivers them' : 'Install a UnifiedPush app, such as ntfy from F-Droid';
    case 'registering':
      return 'Connecting…';
    case 'active':
      return deliveredBy ? `Delivered by ${deliveredBy}` : 'On this phone, even when UOMi is closed';
    default:
      return 'Couldn’t connect. UOMi will try again';
  }
}

/**
 * Default currency, the Notifications switch and the Theme (specs § 13). `prefs` is what the phone has stored (the server
 * keeps none); this renders only once it has loaded, so a write never replaces what is stored with the defaults. The theme
 * is the phone's own (ThemeProvider keeps it): it changes the screen at once, and is also sent to the service where it can be stored.
 */
export function SettingsSection({ prefs }: { prefs: Preferences }) {
  const { scheme, preference: theme, setPreference } = useTheme();
  const services = useServices();
  const queryClient = useQueryClient();
  const save = useMutation({
    mutationFn: (p: Preferences) => services.profile.setPreferences(p),
    onSettled: () => queryClient.invalidateQueries({ queryKey: qk.preferences }), // invalidate: the next read is the stored truth
  });

  const shown = save.isPending ? save.variables : prefs; // the switch moves when it is tapped, not when the write returns
  const push = usePushStatus();
  const showPush = shown.notificationsOn && push.status !== 'unsupported' && push.status !== 'off'; // no push module in this build: no row
  const deliveredBy = push.distributors.find((d) => d.id === push.saved)?.name;

  function pickTheme(next: ThemePreference) {
    const before = theme;
    setPreference(next);
    save.mutate(
      { ...shown, theme: next },
      {
        onError: (e) => {
          if (isNotOnServer(e)) return; // nothing to save it to: the theme stays on this phone
          setPreference(before);
          toast(e.message);
        },
      },
    );
  }

  return (
    <Rows>
      <Row tile={<SymbolTile symbol={CURRENCY_INFO[shown.defaultCurrency].symbol} />} title="Default currency" sub="For new spaces">
        <Select<Currency>
          compact
          label="Default currency"
          value={shown.defaultCurrency}
          options={CURRENCIES.map((c) => ({ value: c, label: c, sub: `${CURRENCY_INFO[c].symbol} ${CURRENCY_INFO[c].name}` }))}
          onChange={(defaultCurrency) =>
            save.mutate({ ...shown, defaultCurrency }, { onSuccess: () => toast(`New spaces will use ${defaultCurrency}`), onError: (e) => toast(e.message) })
          }
        />
      </Row>
      <Row tile={<SpaceIcon name="bell" />} title="Notifications" sub="Alerts on this phone">
        <Switch
          label="Notifications"
          value={shown.notificationsOn}
          onValueChange={(notificationsOn) =>
            save.mutate(
              { ...shown, notificationsOn },
              {
                onSuccess: () => {
                  toast(notificationsOn ? 'Notifications on' : 'Notifications off');
                  void pushManager.sync(); // on: register this phone for push; off: unregister it
                },
                onError: (e) => toast(e.message),
              },
            )
          }
        />
      </Row>
      {showPush && (
        <Row tile={<SpaceIcon name="swap" />} title="Delivery app" sub={pushCaption(push.status, deliveredBy, push.distributors.length)}>
          {push.distributors.length > 0 && (
            <Select<string>
              compact
              label="Delivery app"
              value={push.saved ?? push.distributors[0].id}
              options={push.distributors.map((d) => ({ value: d.id, label: d.name }))}
              onChange={(id) => void push.choose(id)}
            />
          )}
        </Row>
      )}
      <Row tile={<SpaceIcon name={scheme === 'dark' ? 'moon' : 'sun'} />} title="Theme" sub={THEME_CAPTION[theme]}>
        <View style={{ width: THEME_WIDTH }}>
          <Segmented<ThemePreference>
            label="Theme"
            value={theme}
            onChange={pickTheme}
            options={[
              { value: 'light', icon: 'sun', accessibilityLabel: 'Light' },
              { value: 'dark', icon: 'moon', accessibilityLabel: 'Dark' },
            ]}
          />
        </View>
      </Row>
    </Rows>
  );
}
