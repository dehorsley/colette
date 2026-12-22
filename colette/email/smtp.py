import smtplib
from configparser import ConfigParser
from email.errors import MessageError
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from .base import Message, Recipient, is_html

# Seconds to wait for the server before giving up, rather than appearing to hang.
TIMEOUT = 30

# On this port the connection is encrypted from the start, not by STARTTLS.
IMPLICIT_TLS_PORT = 465


class SMTPConnection:
    """
    A context manager for establishing an SMTP connection and sending email messages.

    The connection is encrypted unless the configuration says ``ssl = false``.

    Args:
        cfg (ConfigParser): A configuration object containing email server settings.

    Attributes:
        cfg (ConfigParser): The configuration object passed to the constructor.
        server (smtplib.SMTP): The SMTP server connection object.

    Methods:
        __enter__(): Establishes an SMTP connection and logs in if necessary.
        __exit__(): Closes the SMTP connection.
        send_message(msg: EmailMessage): Sends an email message using the SMTP connection.
    """

    def __init__(self, cfg: ConfigParser):
        self.cfg = cfg
        self.server = None

    def __enter__(self):
        cfg = self.cfg["email"]
        host = cfg["server"]
        port = cfg.getint("port", fallback=587)
        context = None
        if cfg.getboolean("ssl", fallback=True):
            import ssl

            context = ssl.create_default_context()

        if context is not None and port == IMPLICIT_TLS_PORT:
            self.server = smtplib.SMTP_SSL(host, port, timeout=TIMEOUT, context=context)
        else:
            self.server = smtplib.SMTP(host, port, timeout=TIMEOUT)

        try:
            self.server.ehlo()
            if context is not None and port != IMPLICIT_TLS_PORT:
                self.server.starttls(context=context)
            if "username" in cfg:
                self.server.login(cfg["username"], cfg["password"])
        except BaseException:
            self.server.close()
            raise
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        try:
            self.server.quit()
        except OSError:
            # already disconnected; don't hide what went wrong with the messages
            self.server.close()

    def send_message(self, msg: EmailMessage) -> dict:
        """Send a message, returning the recipients the server refused, if any."""
        return self.server.send_message(msg)


def _address(recipient: Recipient) -> Address:
    """The recipient as an email address; raises ValueError if it isn't valid."""
    try:
        address = Address(
            display_name=recipient.name, addr_spec=recipient.email.strip()
        )
    except (ValueError, IndexError, MessageError) as e:
        raise ValueError(str(e)) from e
    if not address.username or not address.domain:
        raise ValueError("incomplete address")
    return address


def _invalid_addresses(msgs: list[Message]) -> list[str]:
    """Describe each recipient whose address can't be used."""
    problems = []
    for recipient in (r for msg in msgs for r in msg.to):
        try:
            _address(recipient)
        except ValueError:
            shown = repr(recipient.email) if recipient.email.strip() else "no address"
            problems.append(f"{recipient.name} ({shown})")
    return problems


def _names(msg: Message) -> str:
    return " and ".join(r.name for r in msg.to)


class SmtpClient:
    """
    A class for sending emails using SMTP protocol.

    Args:
        config (ConfigParser): Configuration object containing email settings.

    """

    def __init__(self, config: ConfigParser):
        self._cfg = config

    def _make_message(self, msg: Message) -> EmailMessage:
        email_msg = EmailMessage()
        subtype = "html" if is_html(msg.body) else "plain"
        email_msg.set_content(msg.body, subtype=subtype)
        email_msg["Subject"] = msg.subject
        email_msg["From"] = self._cfg["email"]["from"]
        email_msg["To"] = [_address(r) for r in msg.to]
        email_msg["Date"] = formatdate(localtime=True)
        senders = email_msg["From"].addresses
        domain = senders[0].domain if senders else ""
        email_msg["Message-ID"] = make_msgid(domain=domain or "localhost")
        return email_msg

    def _preview(self, msgs: list[Message]):
        for msg in msgs:
            print(f"From: {self._cfg['email']['from']}")
            print(f"To: {', '.join(f'{r.name} <{r.email}>' for r in msg.to)}")
            print(f"Subject: {msg.subject}")
            print(f"\n{msg.body}\n")

    def send_email(self, msgs: list[Message], preview=False):
        """
        Sends email messages.

        A message that fails doesn't stop the others from being sent. If any
        failed, raises a RuntimeError at the end that says which.

        Args:
            msgs (list[Message]): List of Message objects to be sent.
            preview (bool, optional): If True, prints the email messages instead of sending them. Defaults to False.
        """
        invalid = _invalid_addresses(msgs)
        if preview:
            self._preview(msgs)
            if invalid:
                print(f"Warning: invalid email address for: {', '.join(invalid)}")
            return
        if invalid:
            raise RuntimeError(
                f"Nothing was sent. Invalid email address for: {', '.join(invalid)}"
            )

        email_msgs = [self._make_message(msg) for msg in msgs]
        failures = []
        with SMTPConnection(self._cfg) as connection:
            for i, (msg, email_msg) in enumerate(zip(msgs, email_msgs)):
                try:
                    refused = connection.send_message(email_msg)
                except smtplib.SMTPServerDisconnected as e:
                    failures.append(f"{_names(msg)}: {e} (may have been sent)")
                    failures += [f"{_names(m)}: not attempted" for m in msgs[i + 1 :]]
                    break
                except smtplib.SMTPException as e:
                    failures.append(f"{_names(msg)}: {e}")
                    continue
                for recipient in msg.to:
                    if (reason := refused.get(_address(recipient).addr_spec)) is None:
                        continue
                    failures.append(
                        f"{recipient.name}: address refused {reason} "
                        "(their partner was emailed)"
                    )

        if failures:
            details = "\n".join(f"  - {f}" for f in failures)
            raise RuntimeError(
                f"Some emails were not sent:\n{details}\n"
                "Every other pair was emailed. To retry without emailing them again, "
                "use `colette email --no-preview --only NAME`, once per pair above."
            )
        print(f"Sent {len(msgs)} emails")
