import smtplib
import ssl
from email.message import EmailMessage

from .config import settings


APP_DOWNLOAD_URL = (
    "https://github.com/arzkhudia09-jpg/TravelAssist/releases/latest/download/TravelAssist.apk"
)


class EmailConfigurationError(Exception):
    pass


def send_invitation_email(
    to_email: str,
    trip_name: str,
    inviter_name: str,
    inviter_email: str,
) -> None:
    if not settings.smtp_email or not settings.smtp_password:
        raise EmailConfigurationError("SMTP_EMAIL and SMTP_PASSWORD must be configured")

    message = EmailMessage()
    message["Subject"] = f"Trip invitation: {trip_name}"
    message["From"] = settings.smtp_email
    message["To"] = to_email
    message.set_content(
        f"{inviter_name} has invited you to {trip_name}.\n\n"
        f"Invited by: {inviter_name}\n"
        f"Sender email: {inviter_email}\n\n"
        "Sign in or create a Travel Assist account with this email address, then open "
        "the Invitations section in the app to accept.\n\n"
        f"Download Travel Assist: {APP_DOWNLOAD_URL}"
    )

    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as smtp:
        smtp.starttls(context=ssl.create_default_context())
        smtp.login(settings.smtp_email, settings.smtp_password)
        refused_recipients = smtp.send_message(message)
        if refused_recipients:
            raise smtplib.SMTPRecipientsRefused(refused_recipients)
