import json
import logging
import smtplib
import ssl
from email.message import EmailMessage
from urllib.request import Request, urlopen

from .config import settings


logger = logging.getLogger(__name__)

APP_DOWNLOAD_URL = (
    "https://github.com/arzkhudia09-jpg/TravelAssist/releases/latest/download/TravelAssist.apk"
)
RESEND_API_URL = "https://api.resend.com/emails"


class EmailConfigurationError(Exception):
    pass


def send_invitation_email(
    to_email: str,
    trip_name: str,
    inviter_name: str,
    inviter_email: str,
) -> None:
    if settings.resend_api_key:
        if not settings.email_from:
            raise EmailConfigurationError("EMAIL_FROM must be set when using RESEND_API_KEY")
        sender = settings.email_from
    elif settings.smtp_email and settings.smtp_password:
        sender = settings.smtp_email
    else:
        raise EmailConfigurationError(
            "Configure RESEND_API_KEY and EMAIL_FROM, or SMTP_EMAIL and SMTP_PASSWORD"
        )

    message = EmailMessage()
    message["Subject"] = f"Trip invitation: {trip_name}"
    message["From"] = sender
    message["To"] = to_email
    message.set_content(
        f"{inviter_name} has invited you to {trip_name}.\n\n"
        f"Invited by: {inviter_name}\n"
        f"Sender email: {inviter_email}\n\n"
        "Sign in or create a Travel Assist account with this email address, then open "
        "the Invitations section in the app to accept.\n\n"
        f"Download Travel Assist: {APP_DOWNLOAD_URL}"
    )

    if settings.resend_api_key:
        payload = {
            "from": sender,
            "to": [to_email],
            "subject": message["Subject"],
            "text": message.get_content(),
        }
        request = Request(
            RESEND_API_URL,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {settings.resend_api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urlopen(request, timeout=15) as response:
            logger.info("Resend accepted an invitation email (HTTP %s)", response.status)
            return

    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as smtp:
        smtp.starttls(context=ssl.create_default_context())
        smtp.login(settings.smtp_email, settings.smtp_password)
        refused_recipients = smtp.send_message(message)
        if refused_recipients:
            raise smtplib.SMTPRecipientsRefused(refused_recipients)
        logger.info("SMTP relay accepted an invitation email")
