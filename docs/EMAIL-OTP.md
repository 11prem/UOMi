# Email OTP: sign-up verification and forgot password (Brevo)

This page covers how UOMi emails one-time codes, how to set up Brevo, and how to check that a real code reaches a real inbox.

## The flows

**Sign-up** (the account exists only after the code is checked)

| Step | Endpoint | Request | Success |
|---|---|---|---|
| Create Account | `POST /auth/register` | `{username, name, email, phone, password, confirm_password}` | `202 {pending_id, masked_email, expires_in_seconds, resend_after_seconds}` |
| Resend code | `POST /auth/otp/resend` | `{id: pending_id}` | `200 {expires_in_seconds, resend_after_seconds}` |
| Verify email | `POST /auth/register/verify` | `{pending_id, code}` | `201 {access_token, refresh_token, ...}`: the account is active and signed in |

**Forgot password** (by username: the code goes to that account's email)

| Step | Endpoint | Request | Success |
|---|---|---|---|
| Forgot Password | `POST /auth/forgot` | `{username}` | `202 {reset_id, masked_email, message, expires_in_seconds, resend_after_seconds}`, the same shape for a username with no account |
| Resend code | `POST /auth/otp/resend` | `{id: reset_id}` | `200` |
| Enter code | `POST /auth/verify-otp` | `{reset_id, code}` | `200 {reset_token, expires_in_seconds}` |
| Set new password | `POST /auth/reset` | `{reset_token, new_password, confirm_password}` | `200 {message, username}`: every session is signed out and a "password changed" email is sent |
| Sign in | `POST /auth/login` | `{username, password}` | `200` tokens |

The mobile screens (`frontend/mobile/app/(auth)/signup.tsx`, `verify.tsx`, `forgot.tsx`, `forgot-otp.tsx`, `reset.tsx`) already call these endpoints through `frontend/mobile/src/services/server/index.ts`.

### Error codes the app shows

| Code | HTTP | When |
|---|---|---|
| `invalid_code` | 400 | the code is wrong |
| `code_expired` | 400 | the code is older than `OTP_TTL_MINUTES` |
| `verification_expired` / `verification_not_found` | 400 / 404 | the sign-up or reset was used up, replaced or forgotten: start again |
| `otp_locked` | 429 | `OTP_MAX_ATTEMPTS` wrong codes: locked for `OTP_LOCK_MINUTES` (`retry_after_seconds`) |
| `resend_too_soon` | 429 | inside the resend cooldown (`retry_after_seconds` = seconds left) |
| `too_many_requests` | 429 | the hourly limit per email or username, the sends per request, or the daily cap |
| `email_not_sent` | 503 | **sign-up only**: the email provider did not accept the code email. Nothing was created; try again |
| `reset_session_expired` | 400 | the reset token is wrong, used, or older than `RESET_SESSION_TIMEOUT_MINUTES` |

### How the codes are protected (all on the server)

- Six digits from `secrets` (cryptographically random). Only an HMAC of the code, bound to the email address, is stored.
- Sign-up codes and reset codes are in separate columns and use separate id formats (`su_…` and `pw_…`), so one can never be used for the other.
- Wrong guesses are counted in one atomic `UPDATE`, so parallel guesses cannot get past the limit. Activation, reset-token issue and password change are each one conditional `UPDATE`: of two parallel requests with the same code or token, only one succeeds.
- A resend replaces the previous code. If the resend email fails, the previous code is put back so it still works.
- Forgot password replies the same way for every username, and its email is sent **after** the reply, so neither the reply nor its timing shows whether an account exists. For the same reason a provider failure on that email is only logged.
- Neither the code, the API key, nor the full email address is written to the logs (the `console` backend is the exception: it prints the email, and production refuses to start with it).

## Brevo setup

1. Create a Brevo account at brevo.com.
2. **Verify a sender:** in Brevo go to *Senders, domains & dedicated IPs > Senders*, add the address you will send from, and click the confirmation link Brevo emails to it. For best inbox placement, also authenticate the domain (*Domains*: add the DKIM and DMARC records Brevo shows). Emails from an unverified sender are rejected.
3. **Create an API key:** go to *SMTP & API > API keys > Generate a new API key*. It starts with `xkeysib-`. Copy it once. If you use *Authorised IPs*, add your server's public IP, or Brevo replies 401.
4. In `backend/.env` (copy it from `backend/.env.example`; git ignores `.env`):

   ```dotenv
   EMAIL_BACKEND=brevo
   BREVO_API_KEY=xkeysib-...your key...
   BREVO_FROM=UOMi <no-reply@yourdomain.com>
   ```

   The API refuses to start when `EMAIL_BACKEND=brevo` and either value is missing.
5. Never commit `.env` and never paste the key into chat, tickets or screenshots. If a key leaks, delete it in Brevo and generate a new one.

### Accepted is not delivered

When Brevo replies `201` with a `messageId`, it has **accepted** the email for sending. The server logs `Brevo accepted an email to ka***@example.com (messageId <...>)`. The email can still bounce, be blocked, or land in spam after that. To confirm **delivery**, check the inbox (and the spam folder), or look the message up in Brevo under *Transactional > Logs*.

### Troubleshooting

| Server log says | Cause | Fix |
|---|---|---|
| `Brevo refused ... auth: HTTP 401 unauthorized` | wrong, deleted or IP-restricted key | generate a new key, or authorise your IP |
| `Brevo refused ... sender: HTTP 400 ...` | `BREVO_FROM` is not a verified sender | verify the sender in Brevo, or fix `BREVO_FROM` |
| `Brevo refused ... rejected: HTTP 400 ...` | Brevo refused this recipient or message | check the address; look at Brevo's transactional logs |
| `rate_limited: HTTP 429` | Brevo's sending limit (the free plan sends 300 emails a day) | wait, or upgrade the plan |
| `Could not reach Brevo ... network` | no internet, DNS, proxy or firewall | check outbound HTTPS to `api.brevo.com:443` |
| API accepted, nothing in inbox | spam filtering, or the domain is not authenticated | check spam; set up DKIM/DMARC; check *Transactional > Logs* |

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `EMAIL_BACKEND` | `console` | `console` (prints the email, development only), `brevo`, or `smtp` |
| `BREVO_API_KEY` | | Brevo API key (secret) |
| `BREVO_FROM` | | verified sender, `address` or `Name <address>` |
| `BREVO_TIMEOUT_SECONDS` | `10` | how long to wait for Brevo |
| `OTP_TTL_MINUTES` | `5` | how long a code is valid |
| `OTP_MAX_ATTEMPTS` / `OTP_LOCK_MINUTES` | `5` / `10` | wrong codes before the lock, and how long it lasts |
| `OTP_RESEND_COOLDOWN_SECONDS` | `30` | wait between codes |
| `OTP_MAX_SENDS_PER_REQUEST` | `3` | emails per sign-up or reset (the first plus resends) |
| `OTP_MAX_REQUESTS_PER_HOUR` | `3` | new sign-ups per email, or resets per username, per hour |
| `EMAIL_DAILY_CAP` | `1000` | codes the whole API sends per 24 hours |
| `RESET_SESSION_TIMEOUT_MINUTES` | `10` | time to set the new password after the code is accepted |
| `REGISTER_/FORGOT_/RESEND_/VERIFY_OTP_MAX_PER_IP_PER_HOUR` | `20/10/30/30` | per-IP limits |

The rate counters are kept in memory: they are per API process and reset on restart.

## Run it

Backend (PowerShell, from `backend/`):

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env      # then set SECRET_KEY and the BREVO_* values
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

There is no migration step for this feature: the tables are created at start-up, and no columns were added.

Tests (from `backend/`; Brevo is mocked, nothing is emailed):

```powershell
.venv\Scripts\python -m pytest tests -q
```

App (from `frontend/mobile/`, needs Node.js):

```powershell
npm install
$env:EXPO_PUBLIC_API_URL = 'http://<your-laptop-LAN-IP>:8000'
npm start
```

Or long-press the UOMi wordmark on Welcome to set the server address on the phone.

## Check real delivery by hand

With `EMAIL_BACKEND=brevo`, a verified sender, and the backend running:

1. In the app: **Create Account** with an email address you can open. The server log shows `Brevo accepted an email ... (messageId ...)`.
2. Open the inbox (and spam). The subject is "Verify your UOMi email address". Enter the code: you land signed in.
3. Sign out, then sign in with the new account.
4. **Forgot password** with that username. The email subject is "Reset your UOMi password". Enter the code, set a new password.
5. A "Your UOMi password was changed" email arrives.
6. Sign in with the old password (refused), then with the new one (works).
7. Negative checks: a wrong code shows "That code is incorrect"; wait more than 5 minutes and the code shows "Code expired"; "Resend code" before the countdown ends is refused.

The same check without the app (PowerShell; replace the values):

```powershell
$api = 'http://localhost:8000'
$r = Invoke-RestMethod -Method Post "$api/auth/register" -ContentType 'application/json' -Body (@{username='otptest1'; name='OTP Test'; email='you@yourmail.com'; phone='9876543210'; password='Passw0rd!x'; confirm_password='Passw0rd!x'} | ConvertTo-Json)
$code = Read-Host 'Code from the email'
Invoke-RestMethod -Method Post "$api/auth/register/verify" -ContentType 'application/json' -Body (@{pending_id=$r.pending_id; code=$code} | ConvertTo-Json)
```
