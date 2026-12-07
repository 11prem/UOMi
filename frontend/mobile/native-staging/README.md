# native-staging

`uomi-push/` is the native half of push notifications: Kotlin for Android (UnifiedPush). It is kept
here, **not** in `modules/`, on purpose: Expo builds every folder in `modules/` automatically, and this code has been written but
**never compiled** (the machine it was written on has no JDK or Android SDK). An uncompiled module in `modules/` could break
the APK build that works today.

The app does not need it to run. Without it, `loadNativePush()` returns nothing, the Profile screen shows no push row, and everything
behaves as before.

To switch it on, copy it (do not move it) and build:

```powershell
cd frontend\mobile
Copy-Item -Recurse native-staging\uomi-push modules\uomi-push
.\scripts\build-apk.ps1
```

To switch it off again, delete `modules\uomi-push`. Full steps, the checks to run, and the real-device checklist: `docs/push-notifications.md`.

## What is in it

| File | Does |
|---|---|
| `expo-module.config.json` | Names the module for Android. Expo's autolinking accepts it. |
| `android/.../UomiPushModule.kt` | What JavaScript can ask: list and choose a distributor, register, read the saved address, unregister |
| `android/.../UomiPushService.kt` | Started by the UnifiedPush connector when a push arrives, **even with the app closed**: saves the address, shows the notification |
| `android/.../NotificationRenderer.kt` | Builds the notification: UOMi bell icon, its own channel, sound, full text on the lock screen, tap opens a `uomi://` link |
| `android/.../UomiPushStore.kt`, `UomiPushEvents.kt` | The address survives restarts; events reach JavaScript only while it runs |

## How it differs from the `expo-unified-push` package it was adapted from (MIT)

- No `embedded-fcm-distributor`: no Firebase library and no fake "Internal FCM" distributor in the list.
- Built with SDK 58's module template (`expo-module-gradle-plugin`). The package pins an old Kotlin serialization plugin that does not fit SDK 58's Kotlin 2.2.
- No JSON library at all: Android's own `org.json` reads the payload.
- Shows the UOMi icon and a high-importance channel, not Android's built-in chat icon.
- A tap opens the link without clearing the task, and only a `uomi://` link to this app is ever opened.
- The address is saved on the phone, so one that arrives while the app is closed is not lost.
