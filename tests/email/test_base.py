import datetime
from textwrap import dedent
from unittest.mock import patch

import pytest
from jinja2 import DictLoader, Environment, TemplateNotFound
from jinja2.exceptions import SecurityError

from colette.email import Recipient, render_messages, template_environment
from colette.solver import Pair, Person, RoundConfig, Solution


@pytest.fixture
def round_config():
    people = {
        "Alice": Person("Alice", "Org1", True, "blag@example.com"),
        "Bob": Person("Bob", "Org2", True, "blag@example.com"),
        "Charlie": Person("Charlie", "Org1", True, "blag@example.com"),
        "Dave": Person("Dave", "Org2", True, "blag@example.com"),
    }

    overrides = {}
    return RoundConfig(
        number=3,
        people=people,
        date=datetime.date(2023, 11, 1),
        overrides=overrides,
    )


@pytest.fixture
def solution(round_config):
    people = round_config.people
    pairs = {
        Pair(people["Alice"], people["Dave"]),
        Pair(people["Bob"], people["Charlie"]),
    }
    caviats = {
        Pair(people["Alice"], people["Dave"]): ["No peanuts"],
        Pair(people["Bob"], people["Charlie"]): ["No shellfish"],
    }
    return Solution(3, 2, pairs, caviats)


@pytest.fixture
def env():
    return Environment(
        loader=DictLoader(
            {
                "body.html": dedent(
                    """\
        Hi {{ primary.name }} and {{ secondary.name }},

        You're having lunch for this months round of CR.

        Cheers,
        Colette
        """
                ),
                "subject.txt": dedent(
                    """\
        Colette Round {{ round_config.number }} ({{ round_config.date.strftime('%b') }})
        """
                ),
            }
        )
    )


def test_render_messages(round_config, solution, env):
    msgs = render_messages(solution, round_config, env)

    assert len(msgs) == 2

    alice_dave_msg = next(
        msg
        for msg in msgs
        if msg.to
        == [
            Recipient("Alice", "blag@example.com"),
            Recipient("Dave", "blag@example.com"),
        ]
    )
    assert alice_dave_msg.subject == "Colette Round 3 (Nov)"
    assert "Hi Alice and Dave" in alice_dave_msg.body

    bob_charlie_msg = next(
        msg
        for msg in msgs
        if msg.to
        == [
            Recipient("Bob", "blag@example.com"),
            Recipient("Charlie", "blag@example.com"),
        ]
    )
    assert bob_charlie_msg.subject == "Colette Round 3 (Nov)"
    assert "Hi Bob and Charlie" in bob_charlie_msg.body


def test_render_messages_template_not_found(round_config, solution):
    with patch("colette.email.base.Environment.get_template") as mock_get_template:
        mock_get_template.side_effect = TemplateNotFound("foo")
        with pytest.raises(TemplateNotFound):
            render_messages(solution, round_config)


@pytest.mark.parametrize(
    "template",
    [
        "{{ cycler.__init__.__globals__ }}",
        "{{ round_config.dump(target) }}",
    ],
)
def test_templates_are_sandboxed(tmp_path, round_config, template):
    target = tmp_path / "written"
    env = template_environment()
    with pytest.raises(SecurityError):
        env.from_string(template).render(round_config=round_config, target=target)
    assert not target.exists()


def test_subject_is_always_one_line(solution, round_config):
    env = template_environment()
    env.loader = DictLoader(
        {"body.html": "Hi", "subject.txt": "{% if primary %}\nCoffee\n{% endif %}\n\n"}
    )
    assert {m.subject for m in render_messages(solution, round_config, env)} == {
        "Coffee"
    }
