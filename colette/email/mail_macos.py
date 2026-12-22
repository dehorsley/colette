# Sends an email using Mail.app on macOS.
from warnings import warn

from appscript import ApplicationNotFoundError, app, k

from .base import Message, is_html


def mail_installed() -> bool:
    """Checks if Mail.app is installed on the system."""
    try:
        app("Mail")
        return True
    except ApplicationNotFoundError:
        return False


def send_email(msgs: list[Message], preview=False):
    """\
    Sends an email using Mail.app on macOS.
    """
    if any(is_html(msg.body) for msg in msgs):
        problem = "Mail.app can't send HTML: recipients would see the tags."
        if not preview:
            raise RuntimeError(
                f"{problem} Nothing was sent. Use a plain-text templates/body.html, "
                "or create email.ini to send over SMTP."
            )
        warn(problem)

    mail = app("Mail")

    for msg in msgs:
        body = msg.body
        subject = msg.subject

        mail_msg = mail.make(
            new=k.outgoing_message,
            with_properties={
                k.subject: subject,
                k.content: body,
            },
        )

        for recipient in msg.to:
            mail_msg.make(
                new=k.recipient,
                with_properties={
                    k.email_address: {
                        k.address: recipient.email,
                        k.name: recipient.name,
                    },
                },
            )

        if preview:
            mail_msg.open()
            mail_msg.activate()
        else:
            mail_msg.send()
