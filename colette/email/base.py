import re
import warnings
from dataclasses import dataclass, field
from os import PathLike
from pathlib import Path

from jinja2 import BaseLoader, Environment, TemplateNotFound
from jinja2.loaders import split_template_path
from jinja2.sandbox import SandboxedEnvironment

from .. import files
from ..models import RoundConfig, Solution

# Templates may be plain text or HTML. Look for real tags, so that something like
# "<someone@example.com>" in a plain-text body isn't mistaken for markup.
_HTML_TAG = re.compile(
    r"<!doctype html|</?(html|head|body|p|div|span|br|a|b|i|em|strong|ul|ol|li"
    r"|table|h[1-6]|img|hr)(\s[^<>]*)?/?>",
    re.IGNORECASE,
)


def is_html(body: str) -> bool:
    """Whether a rendered message body is HTML rather than plain text."""
    return _HTML_TAG.search(body) is not None


@dataclass
class Recipient:
    name: str
    email: str


@dataclass
class Message:
    subject: str
    body: str
    to: list[Recipient]
    cc: list[Recipient] = field(default_factory=list)
    bcc: list[Recipient] = field(default_factory=list)
    attachments: list[str] = field(default_factory=list)


class TemplateLoader(BaseLoader):
    """Load templates from a directory, in any encoding Colette can read."""

    def __init__(self, path: PathLike):
        self.path = Path(path)

    def get_source(self, environment, template):
        file = self.path.joinpath(*split_template_path(template))
        if not file.is_file():
            raise TemplateNotFound(template, f"{template!r} not found in {self.path}")
        return files.read_text(file), str(file), None


class TemplateEnvironment(SandboxedEnvironment):
    """Sandboxed Jinja2 environment used for every email template.

    Templates only need to format the data they are given. On top of Jinja's own
    sandbox, this refuses calls to Colette's own methods, some of which read and
    write files (e.g. ``round_config.dump(path)``).
    """

    def is_safe_callable(self, obj) -> bool:
        module = getattr(obj, "__module__", None) or ""
        if module.split(".")[0] == __name__.split(".")[0]:
            return False
        return super().is_safe_callable(obj)


def template_environment(path: PathLike | None = None) -> Environment:
    """Environment for rendering email templates, loading them from ``path``."""
    loader = None if path is None else TemplateLoader(path)
    return TemplateEnvironment(loader=loader)


def render_messages(
    solution: Solution,
    round_config: RoundConfig,
    env: Environment | None = None,
) -> list[Message]:
    """
    Renders email messages for each pair in the solution.

    Args:
        solution (Solution): The solution object containing pairs and caviats.
        round_config (RoundConfig): The round configuration object.
        env (Environment, optional): A Jinja2 environment object. Defaults to a
        sandboxed environment loading from the "templates" directory.

    Returns:
        list[Message]: A list of Message objects containing the rendered email messages.
    """
    if env is None:
        env = template_environment("templates")
    body_template = env.get_template("body.html")
    subject_template = env.get_template("subject.txt")

    msgs = []
    pairs = sorted(solution.pairs)
    for pair in pairs:
        if pair.primary == pair.secondary:
            warnings.warn(f"{pair.primary} removed from round but won't be emailed")
            # TODO: handle this case
            continue

        primary = pair.primary
        secondary = pair.secondary

        body = body_template.render(
            primary=primary,
            secondary=secondary,
            caviats=solution.caviats.get(pair, []),
            round_config=round_config,
        )

        subject = subject_template.render(
            primary=primary,
            secondary=secondary,
            round_config=round_config,
        )

        msg = Message(
            # a subject is a single line, however the template is laid out
            subject=" ".join(subject.split()),
            body=body,
            to=[
                Recipient(primary.name, primary.email),
                Recipient(secondary.name, secondary.email),
            ],
        )

        msgs.append(msg)

    return msgs
