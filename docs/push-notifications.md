# Push notifications (Member 5)

UOMi push is **Android only**: phones get pushes through **UnifiedPush**. There is no iPhone push. There is **no Firebase, no FCM
and no other Google notification service** anywhere: not in the server, not in the app.

## What was verified, and what was not

| | Status |
|---|---|
| Server on SQLite: registration, queue, worker, retries, dead-address handling, reminders, payloads, deep links, passive polls | **Tested**: 121 tests pass in `backend/tests` after the iPhone code was removed; 16 are skipped (14 need PostgreSQL, 2 need the `cryptography` package, which was not installed on the machine that ran them) |
| Server on **PostgreSQL 17** | **Tested before the iPhone code was removed**: all 181 tests of that time passed on a real PostgreSQL 17 (a throwaway server, not yours). **Not re-run since**: the suite is smaller now, and the `device_registrations` table lost its `device_token` and `environment` columns. That run included row locking between workers, the lock that lets only one process run the reminder jobs, 8 simultaneous registrations, cascade deletes, and the SQL script. Upgrading an existing database that held data left every existing row and table definition unchanged, both by starting the app and by running the SQL script. Two application processes started at the same moment sent every reminder and every push exactly once. |
| **Your own** PostgreSQL | **Not looked at**: it needs a password. Run `python tools\check_database.py` (see PostgreSQL below). |
| Idle sign-out with the 30-second polling on | **Tested** end to end in the app (real session, idle timer and HTTP layer) and on the server |
| Android message encryption (Web Push / RFC 8291) | **Tested** against the real `pywebpush`, with a fake network, before the iPhone code was removed. Those tests were **skipped on the last run** (no `cryptography` package installed). Not against a real push server. |
| App: permission, choosing the delivery app, registering, sign-out, taps, link safety | **Tested** (jest) with a fake phone module |
| The native Android module (`frontend/mobile/native-staging/uomi-push`) | **Written, not compiled and never run.** This machine has no JDK or Android SDK. Expo's autolinking discovers the module and accepts its config; nothing more is proven. |
| A push arriving on a real Android phone (open, background, locked, closed) | **Not tested. Nothing here may be called "working" until it is.** |

## How it fits together

```
card created (expense, payment, reminder...)        notification_service.create_notification
        │  same database transaction                 ├─ the card (what the Notifications screen lists)
        ▼                                            └─ one push_deliveries row per active phone of its owner
   COMMIT ───────────────────────────────────────────────────────────────┐
                                                                          ▼
                                       worker (every PUSH_POLL_SECONDS, outside any request)
                                         Android phone ──► UnifiedPush endpoint (ntfy...) ──► the phone's service shows it
```

A card that is rolled back leaves no push behind, and a push is never sent before its card is saved. A failing push service
never slows or fails the request that made the card.

## Decisions built in (change them in one place each)

- **A phone stays registered after an idle sign-out**, so a closed app still hears about a payment. It is removed when the person
  logs out on purpose, switches Notifications off, the push service says its address is dead, or it has not been seen for
  `DEVICE_RETENTION_DAYS` (60).
- **Several phones per person**, all of them get every push (at most `PUSH_MAX_DEVICES_PER_USER`). Login is unchanged: it still
  allows one signed-in session at a time.
- **The Notifications switch is the phone's own** (as before). Turning it off unregisters this phone; turning it on registers it.
- **A UnifiedPush endpoint must be a public `https://` address**, because the server calls it. Internal addresses, plain http,
  addresses with a password and redirects are refused (`app/utils/push_security.py`).
- **The lock screen shows the full text** (`PUSH_SHOW_DETAILS=true`, the default; a product decision). A signed-out phone still shows it too. `PUSH_SHOW_DETAILS=false`
  makes every push say only "You have a new notification"; a person can also hide sensitive content for all apps in the phone's own settings.
- **The 30-second polling stays** as a fallback if a push does not arrive, and it no longer keeps anyone signed in (see Polling and idle sign-out).
- **Off by default** (`PUSH_ENABLED=false`): a server with no keys behaves exactly as before. Switch it off again to roll back.

## 1. Server setup

```powershell
cd backend
python -m pip install -r requirements.txt     # adds pywebpush, h2, cryptography (exact versions are pinned)
python -m pytest tests -q                     # run before and after you change anything
```

Tables: the API creates the three new tables on start. To create them yourself first, run `backend/sql/push_tables_postgresql.sql`
in pgAdmin (Query Tool, paste, F5). It is safe to run twice and changes nothing existing.
(That script was generated by SQLAlchemy from the models and **has not been run against a live PostgreSQL here**.)

### Android keys (VAPID)

Make the key once, keep it secret, and never commit it. It identifies your server to push servers.

```powershell
python -c "import base64; from cryptography.hazmat.primitives.asymmetric import ec; k=ec.generate_private_key(ec.SECP256R1()); print(base64.urlsafe_b64encode(k.private_numbers().private_value.to_bytes(32,'big')).rstrip(b'=').decode())"
```

Put the printed text in `VAPID_PRIVATE_KEY`, and a contact such as `mailto:you@example.com` in `VAPID_SUBJECT`. The app gets the matching
public key from `GET /notifications/push-config`, so there is nothing to copy into the app. If you lose the key, make a new one: phones
register again on their next launch.

### Settings (`backend/.env`; see `.env.example`)

| Setting | Meaning |
|---|---|
| `PUSH_ENABLED` | `true` to turn push on |
| `PUSH_BACKEND` | `console` only logs each push (development, nothing is sent); `live` really sends. Production requires `live`. |
| `VAPID_PRIVATE_KEY`, `VAPID_SUBJECT` | Android (see above) |
| `PUSH_SHOW_DETAILS` | `false`: the lock screen says only "You have a new notification" |
| `PUSH_MAX_ATTEMPTS`, `PUSH_POLL_SECONDS`, `PUSH_MAX_DEVICES_PER_USER`, `DEVICE_RETENTION_DAYS` | Limits |
| `PUSH_ALLOW_PRIVATE_ENDPOINTS` | Only for a self-hosted ntfy on your own network. Production refuses it. |

On Render the disk is temporary: put the key in an environment variable, not a file. A production server with `PUSH_ENABLED=true`
refuses to start with an unsafe setting (console backend, no VAPID key), with a message that says what to fix.

### Try it without any phone

Set `PUSH_ENABLED=true` and `PUSH_BACKEND=console`, register a device through the API, then make a card. The push appears in the server log.
`POST /notifications/test` sends a test push to the caller's own phones (5 per hour).

### PostgreSQL

The backend uses SQLite unless `DATABASE_URL` is set. This machine had no `backend\.env` and no `DATABASE_URL`, so a server started here would silently use SQLite.

```powershell
# backend\.env  (never commit it)
DATABASE_URL=postgresql+psycopg://USER:PASSWORD@HOST:5432/DBNAME

python -m pip install -r requirements.txt     # psycopg[binary]==3.3.9 is pinned there
python tools\check_database.py                # asks the database whether it matches this code
```

`tools\check_database.py` only reads (on PostgreSQL the whole session is set to READ ONLY), prints no password and no data, and says
**OK** or **NOT OK**. A missing *table* is fine (the API creates it on start). A missing *column* is not: nothing adds a column to a table that
already exists, so the app would fail. Run it against your real database before the first start with this code.

- **Alembic is not needed for this change.** Starting the app (`create_all`) adds the three new tables and never touches an existing table: proved on a
  copy that held data. The `migrations/` folder was removed from `main` by commit `63954cd`; bringing managed migrations back is a separate decision for the team.
- **Running the tests on PostgreSQL** is opt-in and safe by design: the tests drop and re-create every table, so they refuse to run unless the database
  name ends in `_test` and the server is on this machine. They never read `DATABASE_URL`. Create an empty `uomi_test` database first (pgAdmin: right-click
  Databases, Create, Database), then:

```powershell
$env:UOMI_TEST_DATABASE_URL = "postgresql+psycopg://USER:PASSWORD@127.0.0.1:5432/uomi_test"
python -m pytest tests -q          # about a minute; 181 tests
```

### Polling and idle sign-out

The bell badge and the notification lists refresh every 30 seconds while the app is open, as a fallback when a push does not arrive. A request normally
counts as "the person did something", which restarts the idle clock (in the app and on the server), so polling used to stop the idle sign-out from ever
happening. Now those polls are **passive**:

- The app sends `X-UOMi-Passive: 1` on them and does not count them as activity (the idle timer and the saved "last request" time stay where the last real
  action left them). A poll never renews an expired sign-in either (renewing counts as activity); it is skipped until the person's next real request.
- The server still checks a passive poll like any request, so an idle session is **ended by its next poll** with the server's own message, but the poll does
  not move the session's "last activity" clock. This is the one change near the login code, and it is small and off unless the header is sent
  (`dependencies.PASSIVE_HEADER`, `session_service.authenticate_session(touch=...)`).
- A push arriving while the app is open refreshes the badge the same passive way.
- Real actions (opening a screen, tapping, a pull to refresh) count as before.

The app test signs in with the real session and idle timer, polls every 30 seconds, and checks that nothing counted as activity and the person is signed out at
the limit. A control in the same file shows that ordinary requests at the same rate would have kept the person signed in for ever.

## 2. Android

You need a **UnifiedPush distributor app** on the phone. Use **ntfy from F-Droid**: the Google Play build of ntfy may itself depend on
Google's Firebase, and this app cannot tell the two apart (both have the package name `io.heckel.ntfy`). The Profile screen says so.
For testing, ntfy's public server is enough; for real use, run your own over https.

### Turn the native module on (once, on a machine with the JDK and Android SDK)

The module is staged in `frontend/mobile/native-staging/uomi-push` so that an uncompiled module can't break your current APK build.
Expo only picks up modules in `frontend/mobile/modules/`.

```powershell
cd frontend\mobile
Copy-Item -Recurse native-staging\uomi-push modules\uomi-push     # creates modules\ if needed
.\scripts\build-apk.ps1                                            # needs JDK 17+ and the Android SDK (see the script's header)
```

If the build fails, the error will be in `UomiPush*.kt` or its `build.gradle`: they were written against SDK 58's module template and the
UnifiedPush connector 3.0.9, but never compiled. To go back, delete `modules\uomi-push`.

**Check there is no Google service in the app** (from `frontend\mobile\android` after a build):

```powershell
.\gradlew.bat app:dependencies --configuration releaseRuntimeClasspath | Select-String -Pattern "firebase|play-services|gms"
```

It must print nothing.

### Real-phone checklist (USB debugging on, `adb devices` shows the phone)

1. Install the APK and the F-Droid ntfy app. Open UOMi, sign in, open Profile: a **Delivery app** row appears (with one app installed it is chosen for you).
2. In `.env`: `PUSH_ENABLED=true`, `PUSH_BACKEND=live`, the VAPID settings. Restart the server.
3. Profile shows "Delivered by ntfy". Call `POST /notifications/test` as that user: the phone shows "Push notifications are working on this device."
4. Make real cards (add an expense, record a payment). Check each: app open, app in background, screen locked, **app swiped away**.
5. Tap each notification: it opens the expense, payment or space. Tap one while signed out: after signing in it opens.
6. Switch Notifications off, make a card: nothing arrives. Log out, make a card: nothing arrives.
7. Two phones on one account: both receive it. Airplane mode, then back: the push arrives after reconnecting (it expires after a day).

## What is still open

- A real-device test, and the first compile of the native Android module.
- The idle sign-out message in the app (`state/idle.ts`) says "10 minutes" while the server's limit is 30 (`SESSION_IDLE_TIMEOUT_MINUTES`). Cosmetic, not changed.
- Render's free plan sleeps: the in-process worker and the daily reminders only run while the server is awake. Reliable reminders need an always-on instance.
- A tap that arrives while signed out opens its screen after the next sign-in; a link seen while the saved sign-in later turns out invalid is not kept.
