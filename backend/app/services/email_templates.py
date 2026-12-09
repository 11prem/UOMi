"""The emails UOMi sends, each as (subject, plain text, HTML).

  signup_code       Verify your email: the six-digit sign-up code
  reset_code        Reset your password: the six-digit reset code
  password_changed  Your password was changed (no code, no link)

The HTML is a single 600px-max table with inline styles, which is what Gmail, Outlook and phone mail apps all render the
same way; it shrinks to the screen on a phone. Colours are the app's (navy #23308A on a light grey page).

Nothing secret goes in here except the one-time code itself, and the code is only in the body: never in the subject or
the preview text (they show on lock screens and in the provider's logs). Never a password, a token or a key. Every value
that came from a person (their name) is HTML-escaped.
"""

from dataclasses import dataclass
from html import escape

from app.config import settings

NAVY = "#23308A"
INK = "#1B1F2A"
MUTED = "#5F6574"
PAGE = "#F6F7FA"
CARD = "#FFFFFF"
LINE = "#D7DBE3"
CODE_BG = "#EEF0F4"


@dataclass(frozen=True)
class Email:
    subject: str
    text: str
    html: str


def _greeting(name: str | None) -> str:
    first = (name or "").strip().split(" ")[0][:40]
    return f"Hi {first}," if first else "Hi,"


def _layout(*, preheader: str, title: str, greeting: str, paragraphs: list[str], code: str | None, footer: str) -> str:
    app = escape(settings.APP_NAME)
    body = "".join(
        f'<p style="margin:0 0 16px;font-size:15px;line-height:22px;color:{INK};">{p}</p>' for p in paragraphs
    )
    code_block = ""
    if code:
        code_block = (
            f'<table role="presentation" cellpadding="0" cellspacing="0" border="0" align="center" style="margin:8px auto 24px;">'
            f'<tr><td style="background:{CODE_BG};border-radius:12px;padding:16px 28px;font-family:\'Courier New\',Courier,monospace;'
            f'font-size:32px;line-height:36px;letter-spacing:10px;font-weight:700;color:{NAVY};text-align:center;">{escape(code)}</td></tr></table>'
        )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light">
<title>{escape(title)}</title>
</head>
<body style="margin:0;padding:0;background:{PAGE};">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;">{escape(preheader)}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:{PAGE};">
<tr><td align="center" style="padding:24px 12px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:600px;background:{CARD};border:1px solid {LINE};border-radius:16px;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;">
<tr><td style="padding:24px 28px 0;font-size:22px;font-weight:800;color:{NAVY};letter-spacing:0.5px;">{app}</td></tr>
<tr><td style="padding:16px 28px 8px;">
<h1 style="margin:0 0 16px;font-size:20px;line-height:28px;color:{INK};">{escape(title)}</h1>
<p style="margin:0 0 16px;font-size:15px;line-height:22px;color:{INK};">{escape(greeting)}</p>
{body}{code_block}
</td></tr>
<tr><td style="padding:0 28px 24px;border-top:1px solid {LINE};">
<p style="margin:16px 0 0;font-size:12px;line-height:18px;color:{MUTED};">{footer}</p>
</td></tr>
</table>
<p style="margin:16px 0 0;font-size:11px;color:{MUTED};font-family:Arial,sans-serif;">This is an automated message from {app}. Please do not reply.</p>
</td></tr>
</table>
</body>
</html>"""


def _code_email(*, subject: str, title: str, purpose: str, ignore: str, name: str | None, code: str) -> Email:
    minutes = settings.OTP_TTL_MINUTES
    app = settings.APP_NAME
    expiry = f"This code expires in {minutes} minute{'s' if minutes != 1 else ''}."
    warning = f"Never share this code with anyone. {app} staff will never ask you for it."
    text = (
        f"{_greeting(name)}\n\n{purpose}\n\n    {code}\n\n{expiry}\n{warning}\n\n{ignore}\n\n— The {app} team\n"
    )
    html = _layout(
        preheader=f"{title}. {expiry}",
        title=title,
        greeting=_greeting(name),
        paragraphs=[escape(purpose)],
        code=code,
        footer=f"<strong>{escape(expiry)}</strong><br>{escape(warning)}<br><br>{escape(ignore)}",
    )
    return Email(subject=subject, text=text, html=html)


def signup_code(name: str | None, code: str) -> Email:
    app = settings.APP_NAME
    return _code_email(
        subject=f"Verify your {app} email address",
        title="Verify your email address",
        purpose=f"Welcome to {app}! Enter this code in the app to verify your email and finish creating your account:",
        ignore=f"If you did not try to create a {app} account, you can ignore this email: no account will be created.",
        name=name,
        code=code,
    )


def reset_code(name: str | None, code: str) -> Email:
    app = settings.APP_NAME
    return _code_email(
        subject=f"Reset your {app} password",
        title="Reset your password",
        purpose=f"We received a request to reset the password of your {app} account. Enter this code in the app to continue:",
        ignore="If you did not ask to reset your password, ignore this email: your password stays the same.",
        name=name,
        code=code,
    )


def password_changed(name: str | None) -> Email:
    app = settings.APP_NAME
    line1 = f"The password of your {app} account was just changed, and you were signed out on every device."
    line2 = f"If this was you, there is nothing else to do. If it was not, reset your password from the {app} sign-in screen straight away."
    text = f"{_greeting(name)}\n\n{line1}\n\n{line2}\n\n— The {app} team\n"
    html = _layout(
        preheader=f"Your {app} password was changed.",
        title="Your password was changed",
        greeting=_greeting(name),
        paragraphs=[escape(line1), escape(line2)],
        code=None,
        footer=escape(f"You are getting this email because the password of your {app} account was changed."),
    )
    return Email(subject=f"Your {app} password was changed", text=text, html=html)
