import configparser
import smtplib
from unittest.mock import patch

import pytest

from colette.email import Message, Recipient
from colette.email.smtp import SmtpClient


def make_client(extra=""):
    config = configparser.ConfigParser()
    config.read_string(
        f"[email]\nfrom = Robot <robot@example.com>\nserver = smtp.test\n{extra}"
    )
    return SmtpClient(config)


@pytest.fixture
def client():
    return make_client()


@pytest.fixture
def smtp():
    """The connection made by smtplib.SMTP, accepting every message."""
    with patch("smtplib.SMTP") as cls:
        cls.return_value.send_message.return_value = {}
        yield cls.return_value


def pair(first, second):
    return Message(
        subject="Coffee",
        body="Hi",
        to=[
            Recipient(first, f"{first.lower()}@example.com"),
            Recipient(second, f"{second.lower()}@example.com"),
        ],
    )


PAIRS = [pair("Ann", "Bob"), pair("Cat", "Dan"), pair("Eve", "Fay")]


def message(body="Hello", subject="Coffee"):
    return Message(
        subject=subject,
        body=body,
        to=[
            Recipient("Lee, Alice", "alice@example.com"),
            Recipient("Zoë", "bob@example.com"),
        ],
    )


def test_every_recipient_is_addressed(client, smtp):
    client.send_email([message()])

    (sent,) = smtp.send_message.call_args.args
    assert [(a.display_name, a.addr_spec) for a in sent["To"].addresses] == [
        ("Lee, Alice", "alice@example.com"),
        ("Zoë", "bob@example.com"),
    ]


@pytest.mark.parametrize(
    "body, content_type",
    [
        ("<html><body>Hi</body></html>", "text/html"),
        ("Hi<br>there", "text/html"),
        ('<p class="x">Hi</p>', "text/html"),
        ("Hi there, 1 < 2", "text/plain"),
        ("Contact <a@example.com>", "text/plain"),
    ],
)
def test_content_type_matches_body(client, body, content_type):
    msg = client._make_message(message(body))
    assert msg.get_content_type() == content_type
    assert msg.get_content().strip() == body


def test_preview_shows_every_message_and_sends_nothing(client, capsys):
    with patch("smtplib.SMTP") as smtp:
        client.send_email(
            [message("<p>Café</p>", "One"), message(subject="Two")], preview=True
        )

    smtp.assert_not_called()
    out = capsys.readouterr().out
    assert "Subject: One" in out
    assert "Subject: Two" in out
    assert "<p>Café</p>" in out


def test_message_has_date_and_id(client):
    msg = client._make_message(message())
    assert msg["Date"].datetime is not None
    # identifies the sender's domain, not this computer
    assert msg["Message-ID"].endswith("@example.com>")


LOGIN = "username = robot\npassword = secret\n"


def test_connection_is_encrypted_by_default(smtp):
    make_client(LOGIN).send_email(PAIRS)
    calls = [c[0] for c in smtp.method_calls]
    assert calls.index("starttls") < calls.index("login")


def test_no_login_if_encryption_fails(smtp):
    smtp.starttls.side_effect = smtplib.SMTPNotSupportedError("no STARTTLS")
    with pytest.raises(smtplib.SMTPNotSupportedError):
        make_client(LOGIN).send_email(PAIRS)
    smtp.login.assert_not_called()
    smtp.close.assert_called_once()


def test_encryption_can_be_turned_off(smtp):
    make_client("ssl = false").send_email(PAIRS)
    smtp.starttls.assert_not_called()
    assert smtp.send_message.call_count == 3


def test_port_465_uses_implicit_tls(smtp):
    with patch("smtplib.SMTP_SSL") as smtp_ssl:
        smtp_ssl.return_value.send_message.return_value = {}
        make_client("port = 465").send_email(PAIRS)

    assert smtp_ssl.call_args.kwargs["timeout"] > 0
    smtp_ssl.return_value.starttls.assert_not_called()
    assert smtp_ssl.return_value.send_message.call_count == 3
    smtp.send_message.assert_not_called()


def test_one_failure_does_not_stop_the_rest(client, smtp):
    smtp.send_message.side_effect = [{}, smtplib.SMTPDataError(451, b"slow down"), {}]
    with pytest.raises(RuntimeError) as e:
        client.send_email(PAIRS)

    assert smtp.send_message.call_count == 3
    assert "Cat and Dan" in str(e.value)
    assert "Ann" not in str(e.value)
    assert "Fay" not in str(e.value)


def test_disconnection_reports_everyone_left(client, smtp):
    smtp.send_message.side_effect = [{}, smtplib.SMTPServerDisconnected("gone")]
    smtp.quit.side_effect = smtplib.SMTPServerDisconnected("not connected")
    with pytest.raises(RuntimeError) as e:
        client.send_email(PAIRS)

    assert "Cat and Dan: gone (may have been sent)" in str(e.value)
    assert "Eve and Fay: not attempted" in str(e.value)
    assert "Ann" not in str(e.value)


def test_refused_recipient_is_reported(client, smtp):
    smtp.send_message.side_effect = [{"bob@example.com": (550, b"unknown")}, {}, {}]
    with pytest.raises(RuntimeError, match="Bob: address refused") as e:
        client.send_email(PAIRS)
    assert "Ann" not in str(e.value)


@pytest.mark.parametrize("address", ["", " ", "bob", "bob@", "a@b.com; c@d.com"])
def test_invalid_address(client, smtp, capsys, address):
    bad = Message("Coffee", "Hi", [PAIRS[0].to[0], Recipient("Bob", address)])

    # a preview still shows everything, and says who needs fixing
    client.send_email([bad, PAIRS[1]], preview=True)
    out = capsys.readouterr().out
    assert out.count("Subject:") == 2
    assert "Warning: invalid email address for: Bob" in out

    with pytest.raises(RuntimeError, match="Nothing was sent.*Bob"):
        client.send_email([PAIRS[1], bad])
    smtp.send_message.assert_not_called()
