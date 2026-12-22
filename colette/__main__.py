import argparse
import configparser
import datetime
import re
import sys
from inspect import signature
from os import PathLike
from pathlib import Path
from textwrap import dedent

import tomlkit

from . import __version__, files, solver, storage
from .email import render_messages, template_environment

_REMOVE_HEADER = re.compile(r"^\s*\[\[\s*remove\s*\]\]")


def _remove_block_line(source: str, index: int) -> int | None:
    """Return the 1-based line number of the ``index``-th ``[[remove]]`` block.

    Returns ``None`` if it can't be located (e.g. an inline-table block), so
    callers can fall back to reporting the block index.
    """
    seen = 0
    for lineno, line in enumerate(source.splitlines(), start=1):
        if _REMOVE_HEADER.match(line):
            if seen == index:
                return lineno
            seen += 1
    return None


def _email_sender(path: Path):
    """Pick how to send email: SMTP if configured, else a desktop mail client."""
    config_path = path / "email.ini"
    if config_path.exists():
        from .email.smtp import SmtpClient

        # no interpolation, so that a password may contain "%"
        config = configparser.ConfigParser(interpolation=None)
        config.read_string(files.read_text(config_path), source=str(config_path))
        return SmtpClient(config).send_email

    if sys.platform == "darwin":
        from .email import mail_macos, outlook_macos

        if outlook_macos.outlook_installed():
            return outlook_macos.send_email
        return mail_macos.send_email

    if sys.platform == "win32":
        from .email import outlook_windows

        return outlook_windows.send_email

    raise RuntimeError(
        f"No mail client is supported on {sys.platform}. "
        f"Create {config_path} to send email over SMTP."
    )


def email(
    path: PathLike,
    round: int = None,
    preview=True,
    only: list[str] | None = None,
):
    stor = storage.FileStorage(path)
    people = stor.load_people()
    solutions = {s.round: s for s in stor.load_solutions(people)}
    if not solutions:
        raise RuntimeError("No pairings to email. Create some with `colette pair`")
    stor.check_solution_rounds()

    if round is None:
        # infer round from existing solution files
        round = max(solutions)
        print(f"Sending emails for {round=}...")
    elif round not in solutions:
        raise RuntimeError(f"No solution found for round {round}")

    round_config = stor.load_round_config(round, people)
    env = template_environment(stor.path / "templates")
    msgs = render_messages(solutions[round], round_config, env=env)

    if only:
        emailed = {r.name for m in msgs for r in m.to}
        unknown = [name for name in only if name not in emailed]
        if unknown:
            raise RuntimeError(f"Not paired in round {round}: {', '.join(unknown)}")
        msgs = [m for m in msgs if any(r.name in only for r in m.to)]

    # check before sending anything, rather than failing part way through
    missing = sorted({r.name for m in msgs for r in m.to if not r.email.strip()})
    if missing and not preview:
        raise RuntimeError(f"No email address for: {', '.join(missing)}")

    _email_sender(stor.path)(msgs, preview=preview)


def new_round_config(path: PathLike, date: str = None):
    if date is None:
        date = datetime.date.today().isoformat()

    date = tomlkit.date(date.strip())

    store = storage.FileStorage(path)
    people = store.load_people()
    previous_rounds = store.load_solutions(people)

    last_round = len(previous_rounds)
    new_round = last_round + 1

    previous_round_config_path = store.path / f"round_{last_round:06d}.toml"

    if previous_round_config_path.exists():
        new_round_config = tomlkit.parse(files.read_text(previous_round_config_path))

        new_round_config["number"] = new_round
        new_round_config["date"] = date

        # remove [[remove]] blocks whose 'until' date or round has passed
        n_removed = 0
        for i, remove_block in list(enumerate(new_round_config.get("remove", []))):
            # we do it this way to preserve comments

            name = remove_block["name"]

            # a block with no 'until' removes the player indefinitely
            if "until" not in remove_block:
                continue

            if isinstance(remove_block["until"], tomlkit.items.Date):
                if remove_block["until"] < date:
                    print(f"Adding {name} back into the pool")
                    del new_round_config["remove"][i - n_removed]
                    n_removed += 1
                continue

            if isinstance(remove_block["until"], tomlkit.items.Integer):
                if remove_block["until"] < new_round:
                    print(f"Adding {name} back into the pool")
                    del new_round_config["remove"][i - n_removed]
                    n_removed += 1
                continue

            # error if neither date nor round
            until = remove_block["until"]
            line = _remove_block_line(files.read_text(previous_round_config_path), i)
            location = f"on line {line}" if line is not None else f"at index {i}"
            raise ValueError(
                f"Invalid 'until' value for remove block {name!r} {location} of "
                f"{previous_round_config_path}: {until!r} is of type "
                f"{type(until).__name__}; expected a date (YYYY-MM-DD) or an "
                f"integer round number"
            )

    else:
        new_round_config = tomlkit.document()

        new_round_config["number"] = new_round
        new_round_config["date"] = date

    # save new round config
    new_round_config_path = store.path / f"round_{new_round:06d}.toml"
    if new_round_config_path.exists():
        raise RuntimeError(f"Round config {new_round_config_path} already exists")
    files.write_text(new_round_config_path, tomlkit.dumps(new_round_config))

    print(f"Created round config for round {new_round}")


def pair_from_path(path: PathLike):
    store = storage.FileStorage(path)
    people = store.load_people()
    previous_rounds = store.load_solutions(people)

    next_round = len(previous_rounds) + 1

    # If there is a round config for the next round, load that
    try:
        round_config = store.load_round_config(next_round, people)
    except FileNotFoundError as e:
        raise FileNotFoundError(
            f"No round config found for round {next_round}. Create one with `colette new`"
        ) from e

    solution = solver.solve_round(round_config, previous_rounds=previous_rounds)

    print(f"Found pairing for round {next_round}!")

    if solution.cost > 0:
        print(f"Total cost: {solution.cost}")
        ## print caveats
        for pair, caveats in solution.caviats.items():
            if len(caveats) == 0:
                continue

            if pair.primary == pair.secondary:
                print(f"{pair.primary.name}")
            else:
                print(f"{pair.primary.name} and {pair.secondary.name}")
            for caveat in caveats:
                print(f"  - {caveat}")

    store.store_solution(solution)
    store.store_solution(solution, type="csv")


def serve(
    path: PathLike,
    host: str = "127.0.0.1",
    port: int = 8080,
    open_browser=True,
    allow_hosts: list[str] | None = None,
):
    from .web import serve as serve_web

    serve_web(
        path=path,
        host=host,
        port=port,
        open_browser=open_browser,
        allow_hosts=allow_hosts or (),
    )


def main():
    # Names may contain characters that this terminal, or a file the output is
    # redirected to, can't represent. Show a "?" rather than failing part way.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")

    parser = argparse.ArgumentParser(
        "colette",
        description="""\
            Manage a series of coffee roulette sessions!
        """,
    )
    parser.add_argument(
        "--path",
        "-p",
        help="path to directory containing people and round data (default '.')",
        default=".",
    )
    # `serve` is a hidden alias of `web`, so it is left out of the metavar.
    subparsers = parser.add_subparsers(
        title="commands",
        metavar="{new,pair,email,web,version}",
    )

    new_parser = subparsers.add_parser(
        "new",
        help="create a new round configuration",
        description=dedent("""\
            create a new round configuration. If a previous round configuration
            (ie round_nnnnnn.toml) exists, it will be copied and updated with the
            following:

            - round number will be incremented
            - [[remove]] blocks whose 'unitl' date or round has passed will be removed

            TIP: do this early and you can add [[remove]] blocks throughout the
            period between rounds as people go on leave, etc.
            """),
    )
    new_parser.add_argument(
        "date",
        nargs="?",
        help="date of the next round (YYYY-MM-DD); defaults to today",
    )
    new_parser.set_defaults(func=new_round_config)

    pair_parser = subparsers.add_parser(
        "pair",
        help="create pairs for a round",
        description=dedent("""\
            create pairs for a round. If no round is specified, the last round without a
            solution will be used. If no round config exists, a new one will
            be created and solved.
            """),
    )
    pair_parser.set_defaults(func=pair_from_path)

    email_parser = subparsers.add_parser(
        "email",
        help="email the participants of a round",
        description=dedent("""\
        email the participants of the last round — or the round specified —
        their partner and role.
        """),
    )
    email_parser.add_argument(
        "--round",
        "-n",
        help="the number of the round to send the email notification to.",
        type=int,
    )
    email_parser.add_argument(
        "--no-preview",
        "-p",
        dest="preview",
        default=True,
        action="store_false",
        help="don't preview the email before sending",
    )

    email_parser.add_argument(
        "--only",
        action="append",
        metavar="NAME",
        help="only email the pair this person is in, e.g. to retry one that "
        "failed; can be repeated",
    )

    email_parser.set_defaults(func=email)

    def add_web_args(p):
        p.add_argument(
            "--host",
            default="127.0.0.1",
            help="host/interface to bind to (default 127.0.0.1)",
        )
        p.add_argument(
            "--port",
            type=int,
            default=8080,
            help="port to listen on (default 8080)",
        )
        p.add_argument(
            "--allow-host",
            dest="allow_hosts",
            action="append",
            metavar="NAME",
            help="another host name people use to reach this server, when "
            "sharing it with --host; can be repeated",
        )
        p.add_argument(
            "--no-browser",
            dest="open_browser",
            default=True,
            action="store_false",
            help="don't open a browser window on start",
        )
        p.set_defaults(func=serve)

    web_parser = subparsers.add_parser(
        "web",
        help="open the web GUI",
        description=dedent("""\
            open a local web GUI for managing people, rounds, pairings and
            email previews. Operates on the same files as the other commands.
            """),
    )
    add_web_args(web_parser)

    # `serve` is kept as a hidden alias of `web` for backwards compatibility.
    # Omitting `help` keeps it out of the command listing (and the metavar
    # above keeps it out of the usage line).
    serve_parser = subparsers.add_parser("serve")
    add_web_args(serve_parser)

    version_parser = subparsers.add_parser(
        "version",
        help="print the version number",
    )
    version_parser.set_defaults(func=lambda: print(__version__))

    args = parser.parse_args()
    if "func" not in vars(args):
        parser.print_help()
        sys.exit(1)

    args.func(
        **{k: v for k, v in vars(args).items() if k in signature(args.func).parameters}
    )


if __name__ == "__main__":
    main()
