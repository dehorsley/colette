import importlib.util
import sys
from types import ModuleType
from unittest.mock import MagicMock, patch

import pytest

import colette.email
from colette.email import Message, Recipient

MESSAGES = [
    Message(
        subject=f"Coffee {n}",
        body=f"<p>Hi {n}</p>",
        to=[
            Recipient("Alice", "alice@example.com"),
            Recipient("Bob", "bob@example.com"),
        ],
    )
    for n in (1, 2)
]


# --------------------------------------------------------------------------- #
# Windows
# --------------------------------------------------------------------------- #
@pytest.fixture
def windows(monkeypatch):
    """The Windows sender, with a stand-in for Outlook so it runs anywhere."""
    win32com = ModuleType("win32com")
    win32com.client = ModuleType("win32com.client")
    win32com.client.Dispatch = MagicMock()
    monkeypatch.setitem(sys.modules, "win32com", win32com)
    monkeypatch.setitem(sys.modules, "win32com.client", win32com.client)

    # load a private copy, so that no other test sees the stand-in
    spec = importlib.util.spec_from_file_location(
        "colette.email._outlook_windows_under_test",
        f"{colette.email.__path__[0]}/outlook_windows.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    items = [MagicMock(name="item 1"), MagicMock(name="item 2")]
    win32com.client.Dispatch.return_value.CreateItem.side_effect = items
    return module, items


@pytest.mark.parametrize("preview", [True, False])
def test_windows_outlook(windows, preview):
    module, items = windows
    module.send_email(MESSAGES, preview=preview)

    for n, item in enumerate(items, start=1):
        assert item.Subject == f"Coffee {n}"
        assert item.HTMLBody == f"<p>Hi {n}</p>"
        assert item.To == "Alice <alice@example.com>;Bob <bob@example.com>"
        assert item.Display.called is preview
        assert item.Send.called is not preview


# --------------------------------------------------------------------------- #
# macOS
# --------------------------------------------------------------------------- #
macos_only = pytest.mark.skipif(
    sys.platform != "darwin", reason="needs appscript, which is only on macOS"
)


@macos_only
@pytest.mark.parametrize("preview", [True, False])
def test_macos_outlook(preview):
    from appscript import k

    from colette.email import outlook_macos

    items = [MagicMock(name="item 1"), MagicMock(name="item 2")]
    with patch.object(outlook_macos, "app") as app:
        app.return_value.make.side_effect = items
        outlook_macos.send_email(MESSAGES, preview=preview)

    app.assert_called_once_with("Microsoft Outlook")
    created = [c.kwargs["with_properties"] for c in app.return_value.make.mock_calls]
    assert created == [
        {k.subject: "Coffee 1", k.content: "<p>Hi 1</p>"},
        {k.subject: "Coffee 2", k.content: "<p>Hi 2</p>"},
    ]
    for item in items:
        recipients = [
            c.kwargs["with_properties"][k.email_address]
            for c in item.make.call_args_list
        ]
        assert recipients == [
            {k.address: "alice@example.com", k.name: "Alice"},
            {k.address: "bob@example.com", k.name: "Bob"},
        ]
        assert item.open.called is preview
        assert item.send.called is not preview


@macos_only
def test_macos_outlook_installed():
    from appscript import ApplicationNotFoundError

    from colette.email import outlook_macos

    with patch.object(outlook_macos, "app") as app:
        assert outlook_macos.outlook_installed()
        app.side_effect = ApplicationNotFoundError("Microsoft Outlook")
        assert not outlook_macos.outlook_installed()
