import smtplib
import ssl
from email.message import EmailMessage

from .config import settings


class EmailConfigurationError(Exception):
    pass


def send_invitation_email(to_email: str, trip_name: str, inviter_name: str) -> None:
    if not settings.smtp_email or not settings.smtp_password:
        raise EmailConfigurationError("SMTP_EMAIL and SMTP_PASSWORD must be configured")

    message = EmailMessage()
    message["Subject"] = f"You've been invited to join {trip_name} on Travel Assist"
    message["From"] = settings.smtp_email
    message["To"] = to_email
    message.set_content(
        f"{inviter_name} invited you to join the trip \"{trip_name}\" on Travel Assist.\n\n"
        "Sign in or create an account with this email address, then open the Invitations "
        "section in the app to accept."
    )

    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as smtp:
        smtp.starttls(context=ssl.create_default_context())
        smtp.login(settings.smtp_email, settings.smtp_password)
        refused_recipients = smtp.send_message(message)
        if refused_recipients:
            raise smtplib.SMTPRecipientsRefused(refused_recipients)
