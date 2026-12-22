import datetime
import sys
from textwrap import dedent
from unittest.mock import MagicMock, patch

import pytest
import tomlkit

import colette.email
from colette.__main__ import _remove_block_line, email, main, new_round_config


def test_new_round_config_without_previous_remove_block(tmp_path):
    # Regression test for #23
    (tmp_path / "people.csv").write_text(dedent("""\
            name,organisation,email,active
            Alice,Org1,alice@example.com,True
            Bob,Org2,bob@example.com,True
            """))

    (tmp_path / "solution_000001.toml").write_text(dedent("""\
            cost = 0
            round = 1

            [[pair]]
            primary = "Alice"
            secondary = "Bob"
            """))

    # No [[remove]] block in previous config.
    (tmp_path / "round_000001.toml").write_text(dedent("""\
            number = 1
            date = 2026-05-01
            """))

    new_round_config(tmp_path, date="2026-05-08")

    created_config = tomlkit.parse((tmp_path / "round_000002.toml").read_text())
    assert created_config["number"] == 2
    assert created_config["date"] == datetime.date(2026, 5, 8)


def test_new_round_config_defaults_to_today(tmp_path):
    # Regression test for #16
    (tmp_path / "people.csv").write_text(dedent("""\
            name,organisation,email,active
            Alice,Org1,alice@example.com,True
            Bob,Org2,bob@example.com,True
            """))

    (tmp_path / "solution_000001.toml").write_text(dedent("""\
            cost = 0
            round = 1

            [[pair]]
            primary = "Alice"
            secondary = "Bob"
            """))

    (tmp_path / "round_000001.toml").write_text(dedent("""\
            number = 1
            date = 2026-05-01
            """))

    new_round_config(tmp_path)

    created_config = tomlkit.parse((tmp_path / "round_000002.toml").read_text())
    assert created_config["number"] == 2
    assert created_config["date"] == datetime.date.today()


def test_new_round_config_invalid_remove_until_raises_value_error(tmp_path):
    # Regression test for #20: an invalid 'until' value must raise a clear
    # ValueError, not blow up with a secondary exception (e.g. NameError) while
    # building the error message. The message should identify the offending
    # block by name and source line number.
    (tmp_path / "people.csv").write_text(dedent("""\
            name,organisation,email,active
            Alice,Org1,alice@example.com,True
            Bob,Org2,bob@example.com,True
            """))

    (tmp_path / "solution_000001.toml").write_text(dedent("""\
            cost = 0
            round = 1

            [[pair]]
            primary = "Alice"
            secondary = "Bob"
            """))

    # A valid (still-pending) remove block, then one with an invalid 'until'.
    # The invalid block's [[remove]] header is on line 8.
    (tmp_path / "round_000001.toml").write_text(dedent("""\
            number = 1
            date = 2026-05-01

            [[remove]]
            name = "Bob"
            until = 99

            [[remove]]
            name = "Alice"
            until = "soon"
            """))

    with pytest.raises(ValueError) as excinfo:
        new_round_config(tmp_path, date="2026-05-08")

    message = str(excinfo.value)
    assert "Alice" in message
    assert "line 8" in message


def test_new_round_config_remove_without_until_is_kept(tmp_path):
    # A [[remove]] block with no 'until' removes the player indefinitely, so it
    # must be carried over to the new round rather than raising NonExistentKey.
    (tmp_path / "people.csv").write_text(dedent("""\
            name,organisation,email,active
            Alice,Org1,alice@example.com,True
            Bob,Org2,bob@example.com,True
            """))

    (tmp_path / "solution_000001.toml").write_text(dedent("""\
            cost = 0
            round = 1

            [[pair]]
            primary = "Alice"
            secondary = "Bob"
            """))

    # An expired block (should go) and an indefinite one (should stay).
    (tmp_path / "round_000001.toml").write_text(dedent("""\
            number = 1
            date = 2026-05-01

            [[remove]]
            name = "Bob"
            until = 2026-05-02

            [[remove]]
            name = "Alice"
            """))

    new_round_config(tmp_path, date="2026-05-08")

    created_config = tomlkit.parse((tmp_path / "round_000002.toml").read_text())
    assert [r["name"] for r in created_config["remove"]] == ["Alice"]
    assert "until" not in created_config["remove"][0]


def test_remove_block_line_finds_nth_header():
    source = dedent("""\
            number = 1
            date = 2026-05-01

            [[remove]]
            name = "Bob"
            until = 99

            [[remove]]
            name = "Alice"
            until = "soon"
            """)
    assert _remove_block_line(source, 0) == 4
    assert _remove_block_line(source, 1) == 8


def test_remove_block_line_handles_whitespace_in_header():
    source = dedent("""\
            [[ remove ]]
              [[remove]]
            """)
    assert _remove_block_line(source, 0) == 1
    assert _remove_block_line(source, 1) == 2


def test_remove_block_line_ignores_similar_table_names():
    source = dedent("""\
            [[removed]]
            name = "x"

            [[remove]]
            name = "Bob"
            """)
    assert _remove_block_line(source, 0) == 4


def test_remove_block_line_returns_none_when_not_found():
    source = dedent("""\
            [[remove]]
            name = "Bob"
            """)
    assert _remove_block_line(source, 1) is None
    assert _remove_block_line("", 0) is None


@pytest.fixture
def paired(tmp_path, monkeypatch):
    """A working directory with one solved round, which isn't the cwd."""
    path = tmp_path / "roulette"
    (path / "templates").mkdir(parents=True)
    (path / "templates" / "subject.txt").write_text("Coffee")
    (path / "templates" / "body.html").write_text("Hi {{ primary.name }}")
    (path / "people.csv").write_text(
        "name,organisation,email,active\n"
        "Alice,Org1,alice@example.com,1\n"
        "Bob,Org2,bob@example.com,1\n"
    )
    (path / "round_000001.toml").write_text("number = 1\ndate = 2026-01-01\n")
    (path / "solution_000001.csv").write_text("primary,secondary\nAlice,Bob\n")
    monkeypatch.chdir(tmp_path)
    return path


@pytest.fixture
def desktop_clients(monkeypatch):
    """Stand-ins for the desktop mail clients, so that no real one is used."""
    clients = {}
    for name in ("outlook_macos", "mail_macos", "outlook_windows"):
        clients[name] = MagicMock()
        monkeypatch.setitem(sys.modules, f"colette.email.{name}", clients[name])
        monkeypatch.setattr(colette.email, name, clients[name], raising=False)
    return clients


@pytest.mark.parametrize("platform", ["darwin", "win32", "linux"])
def test_email_ini_selects_smtp(paired, desktop_clients, monkeypatch, platform):
    monkeypatch.setattr(sys, "platform", platform)
    (paired / "email.ini").write_text(
        "[email]\nfrom = robot@example.com\nserver = smtp.test\n"
        "username = robot\npassword = 100%secret\n"
    )
    with patch("smtplib.SMTP") as smtp, patch("ssl.create_default_context"):
        smtp.return_value.send_message.return_value = {}
        email(paired, preview=False)

    smtp.return_value.login.assert_called_once_with("robot", "100%secret")
    smtp.return_value.send_message.assert_called_once()
    for client in desktop_clients.values():
        client.send_email.assert_not_called()


@pytest.mark.parametrize(
    "platform, outlook_installed, expected",
    [
        ("darwin", True, "outlook_macos"),
        ("darwin", False, "mail_macos"),
        ("win32", True, "outlook_windows"),
    ],
)
def test_email_uses_desktop_client_without_email_ini(
    paired, desktop_clients, monkeypatch, platform, outlook_installed, expected
):
    monkeypatch.setattr(sys, "platform", platform)
    desktop_clients["outlook_macos"].outlook_installed.return_value = outlook_installed
    email(paired)

    used = [n for n, c in desktop_clients.items() if c.send_email.called]
    assert used == [expected]


def test_email_without_any_client_explains_smtp(paired, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(RuntimeError, match="email.ini"):
        email(paired)


def test_email_refuses_to_send_with_missing_address(paired, desktop_clients):
    people = paired / "people.csv"
    people.write_text(people.read_text().replace("bob@example.com", ""))
    with pytest.raises(RuntimeError, match="Bob"):
        email(paired, preview=False)
    for client in desktop_clients.values():
        client.send_email.assert_not_called()


def test_email_unknown_round(paired):
    with pytest.raises(RuntimeError, match="round 7"):
        email(paired, round=7)


def test_email_only_named_pairs(paired, desktop_clients, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    with (paired / "people.csv").open("a") as f:
        f.write("Cat,Org1,cat@example.com,1\nDan,Org2,,1\n")
    (paired / "solution_000001.csv").write_text(
        "primary,secondary\nAlice,Bob\nCat,Dan\n"
    )
    # Dan has no address, but isn't being emailed
    email(paired, preview=False, only=["Bob"])

    (msgs,) = desktop_clients["outlook_windows"].send_email.call_args.args
    assert [[r.name for r in m.to] for m in msgs] == [["Alice", "Bob"]]

    with pytest.raises(RuntimeError, match="Zed"):
        email(paired, only=["Zed"])


@pytest.mark.parametrize(
    "copy, message",
    [
        ("solution_000002.toml", "solution_000002.toml says it is for round 1"),
        ("solution_backup.toml", "are both for round 1"),
    ],
)
def test_email_refuses_ambiguous_solutions(paired, desktop_clients, copy, message):
    solution = 'cost = 0\nround = 1\n[[pair]]\nprimary = "Alice"\nsecondary = "Bob"\n'
    (paired / "solution_000001.toml").write_text(solution)
    (paired / copy).write_text(solution)
    with pytest.raises(ValueError, match=message):
        email(paired)


@pytest.mark.parametrize(
    "until, returns",
    [
        # the next round is number 2, on 2026-05-08
        ("1", True),
        ("2", False),  # still listed, but no longer removed from round 2
        ("3", False),
        ("2026-05-07", True),
        ("2026-05-08", False),
        ("2026-05-09", False),
    ],
)
def test_new_round_config_brings_people_back(tmp_path, capsys, until, returns):
    (tmp_path / "people.csv").write_text(
        "name,organisation,email,active\nAlice,Org1,,1\nBob,Org2,,1\nCat,Org3,,1\n"
    )
    (tmp_path / "solution_000001.csv").write_text("primary,secondary\nAlice,Bob\n")
    # surrounded by others, to check that the right block goes
    (tmp_path / "round_000001.toml").write_text(
        dedent(f"""\
            number = 1
            date = 2026-05-01

            [[remove]]
            name = "Alice" # indefinitely

            [[remove]]
            name = "Bob"
            until = {until}

            [[remove]]
            name = "Cat"
            until = 9
            """)
    )

    new_round_config(tmp_path, date="2026-05-08")

    source = (tmp_path / "round_000002.toml").read_text()
    names = [r["name"] for r in tomlkit.parse(source)["remove"]]
    assert names == (["Alice", "Cat"] if returns else ["Alice", "Bob", "Cat"])
    assert "# indefinitely" in source
    assert ("Adding Bob back" in capsys.readouterr().out) is returns


def test_new_round_config_brings_several_people_back(tmp_path):
    (tmp_path / "people.csv").write_text("name,organisation,email,active\n")
    (tmp_path / "solution_000001.toml").write_text("cost = 0\nround = 1\npair = []\n")
    (tmp_path / "round_000001.toml").write_text(
        "number = 1\ndate = 2026-05-01\n"
        + "".join(
            f'[[remove]]\nname = "{name}"\nuntil = {until}\n'
            for name, until in [("A", 1), ("B", 5), ("C", "2026-05-02"), ("D", 1)]
        )
    )
    new_round_config(tmp_path, date="2026-05-08")
    doc = tomlkit.parse((tmp_path / "round_000002.toml").read_text())
    assert [r["name"] for r in doc["remove"]] == ["B"]


# --------------------------------------------------------------------------- #
# the command line itself
# --------------------------------------------------------------------------- #
@pytest.fixture
def run(monkeypatch):
    def run(*args):
        monkeypatch.setattr(sys, "argv", ["colette", *map(str, args)])
        main()

    return run


def test_cli_new_then_pair(tmp_path, run, capsys):
    (tmp_path / "people.csv").write_text(
        "name,organisation,email,active\nAlice,Org1,,1\nBob,Org1,,1\n"
    )
    run("--path", tmp_path, "new", "2026-05-08")
    doc = tomlkit.parse((tmp_path / "round_000001.toml").read_text())
    assert doc["date"] == datetime.date(2026, 5, 8)

    capsys.readouterr()
    run("-p", tmp_path, "pair")
    out = capsys.readouterr().out
    assert "are in the same organisation" in out
    assert (tmp_path / "solution_000001.toml").exists()
    assert (tmp_path / "solution_000001.csv").exists()


def test_cli_pair_needs_a_round(tmp_path, run):
    (tmp_path / "people.csv").write_text("name,organisation,email,active\n")
    with pytest.raises(FileNotFoundError, match="colette new"):
        run("--path", tmp_path, "pair")


@pytest.mark.parametrize(
    "args, preview, pairs",
    [
        ([], True, [["Alice", "Bob"], ["Cat", "Dan"]]),
        (["--no-preview"], False, [["Alice", "Bob"], ["Cat", "Dan"]]),
        (["-p", "--only", "Dan"], False, [["Cat", "Dan"]]),
        (["--only", "Dan", "--only", "Bob"], True, [["Alice", "Bob"], ["Cat", "Dan"]]),
        (["--round", "1"], True, [["Alice", "Dan"]]),
        (["-n", "1", "--no-preview"], False, [["Alice", "Dan"]]),
    ],
)
def test_cli_email(paired, desktop_clients, monkeypatch, run, args, preview, pairs):
    monkeypatch.setattr(sys, "platform", "win32")
    with (paired / "people.csv").open("a") as f:
        f.write("Cat,Org1,cat@example.com,1\nDan,Org2,dan@example.com,1\n")
    (paired / "solution_000001.csv").write_text("primary,secondary\nAlice,Dan\n")
    (paired / "round_000002.toml").write_text("number = 2\ndate = 2026-02-01\n")
    (paired / "solution_000002.csv").write_text(
        "primary,secondary\nAlice,Bob\nCat,Dan\n"
    )

    run("--path", paired, "email", *args)

    call = desktop_clients["outlook_windows"].send_email.call_args
    assert call.kwargs == {"preview": preview}
    assert [[r.name for r in m.to] for m in call.args[0]] == pairs


@pytest.mark.parametrize("command", ["web", "serve"])
def test_cli_web(tmp_path, run, command):
    with patch("colette.web.serve") as serve:
        run(command)
        assert serve.call_args.kwargs == {
            "path": ".",
            "host": "127.0.0.1",
            "port": 8080,
            "open_browser": True,
            "allow_hosts": (),
        }

        run(
            *("--path", tmp_path, command, "--host", "0.0.0.0", "--port", "9000"),
            *("--no-browser", "--allow-host", "a.lan", "--allow-host", "b.lan"),
        )
        assert serve.call_args.kwargs == {
            "path": str(tmp_path),
            "host": "0.0.0.0",
            "port": 9000,
            "open_browser": False,
            "allow_hosts": ["a.lan", "b.lan"],
        }


def test_cli_version_and_help(run, capsys):
    run("version")
    assert capsys.readouterr().out.strip() == colette.__version__

    with pytest.raises(SystemExit) as e:
        run()
    assert e.value.code == 1
    assert "usage: colette" in capsys.readouterr().out
