import json
import logging
import smtplib
import ssl
from base64 import b64encode
from email.message import EmailMessage
from urllib.request import Request, urlopen

from .config import settings


logger = logging.getLogger(__name__)

APP_DOWNLOAD_URL = (
    "https://github.com/arzkhudia09-jpg/TravelAssist/releases/latest/download/TravelAssist.apk"
)
RESEND_API_URL = "https://api.resend.com/emails"
MAILJET_API_URL = "https://api.mailjet.com/v3.1/send"


class EmailConfigurationError(Exception):
    pass


class EmailDeliveryError(OSError):
    pass


def send_invitation_email(
    to_email: str,
    trip_name: str,
    inviter_name: str,
    inviter_email: str,
) -> None:
    mailjet_configured = any((
        settings.mailjet_api_key,
        settings.mailjet_secret_key,
        settings.mailjet_from_email,
    ))
    if mailjet_configured:
        if not all((settings.mailjet_api_key, settings.mailjet_secret_key, settings.mailjet_from_email)):
            raise EmailConfigurationError(
                "MAILJET_API_KEY, MAILJET_SECRET_KEY, and MAILJET_FROM_EMAIL must all be configured"
            )
        sender = settings.mailjet_from_email
    elif settings.resend_api_key:
        if not settings.email_from:
            raise EmailConfigurationError("EMAIL_FROM must be set when using RESEND_API_KEY")
        sender = settings.email_from
    elif settings.smtp_email and settings.smtp_password:
        sender = settings.smtp_email
    else:
        raise EmailConfigurationError(
            "Configure Mailjet, Resend, or SMTP email settings"
        )

    message = EmailMessage()
    message["Subject"] = f"Trip invitation: {trip_name}"
    message["From"] = (
        f"{settings.mailjet_from_name} <{sender}>"
        if mailjet_configured
        else sender
    )
    message["To"] = to_email
    message.set_content(
        f"{inviter_name} has invited you to {trip_name}.\n\n"
        f"Invited by: {inviter_name}\n"
        f"Sender email: {inviter_email}\n\n"
        "Sign in or create a Travel Assist account with this email address, then open "
        "the Invitations section in the app to accept.\n\n"
        f"Download Travel Assist: {APP_DOWNLOAD_URL}"
    )

    if settings.resend_api_key and not mailjet_configured:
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

    if mailjet_configured:
        payload = {
            "Messages": [{
                "From": {
                    "Email": settings.mailjet_from_email,
                    "Name": settings.mailjet_from_name,
                },
                "To": [{"Email": to_email}],
                "Subject": message["Subject"],
                "TextPart": message.get_content(),
            }],
        }
        credentials = b64encode(
            f"{settings.mailjet_api_key}:{settings.mailjet_secret_key}".encode("utf-8")
        ).decode("ascii")
        request = Request(
            MAILJET_API_URL,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Basic {credentials}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urlopen(request, timeout=15) as response:
            try:
                result = json.loads(response.read())
            except (json.JSONDecodeError, UnicodeDecodeError) as error:
                raise EmailDeliveryError("Mailjet returned an invalid response") from error
            messages = result.get("Messages") if isinstance(result, dict) else None
            first_message = messages[0] if isinstance(messages, list) and messages else None
            if not isinstance(first_message, dict) or first_message.get("Status") != "success":
                raise EmailDeliveryError("Mailjet did not accept the invitation email")
            logger.info("Mailjet accepted an invitation email (HTTP %s)", response.status)
        return

    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as smtp:
        smtp.starttls(context=ssl.create_default_context())
        smtp.login(settings.smtp_email, settings.smtp_password)
        refused_recipients = smtp.send_message(message)
        if refused_recipients:
            raise smtplib.SMTPRecipientsRefused(refused_recipients)
        logger.info("SMTP relay accepted an invitation email")
