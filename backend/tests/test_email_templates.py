"""The email templates: purpose, code placement, escaping."""

from app.config import settings
from app.services import email_templates


def test_signup_and_reset_have_different_subjects_and_purposes():
    signup = email_templates.signup_code("Kabir Rao", "482913")
    reset = email_templates.reset_code("Kabir Rao", "482913")
    assert signup.subject != reset.subject
    assert "Verify" in signup.subject and "UOMi" in signup.subject
    assert "Reset" in reset.subject and "UOMi" in reset.subject
    assert "verify your email" in signup.text.lower()
    assert "reset the password" in reset.text.lower()


def test_code_is_in_the_body_but_not_the_subject_or_preview():
    for message in (email_templates.signup_code("Kabir", "482913"), email_templates.reset_code("Kabir", "482913")):
        assert "482913" in message.text
        assert "482913" in message.html
        assert "482913" not in message.subject
        preview = message.html.split('<div style="display:none', 1)[1].split("</div>", 1)[0]
        assert "482913" not in preview


def test_code_emails_state_expiry_and_warning():
    message = email_templates.signup_code("Kabir", "482913")
    assert f"expires in {settings.OTP_TTL_MINUTES} minutes" in message.text
    assert "Never share this code" in message.text
    assert "Never share this code" in message.html
    assert 'name="viewport"' in message.html  # mobile layout
    assert "max-width:600px" in message.html


def test_greeting_uses_first_name_and_escapes_html():
    message = email_templates.signup_code("<script>alert(1)</script> Rao", "111222")
    assert "<script>" not in message.html
    assert "&lt;script&gt;" in message.html
    assert email_templates.reset_code("Kabir Rao", "111222").text.startswith("Hi Kabir,")
    assert email_templates.reset_code("", "111222").text.startswith("Hi,")


def test_password_changed_email_has_no_code_or_secret():
    message = email_templates.password_changed("Kabir")
    assert message.subject == f"Your {settings.APP_NAME} password was changed"
    assert "signed out on every device" in message.text
    assert not any(char.isdigit() for char in message.text.replace(settings.APP_NAME, ""))
