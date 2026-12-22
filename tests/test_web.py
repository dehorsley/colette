import datetime
import json
import os
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from contextlib import closing
from pathlib import Path
from textwrap import dedent

import pytest

from colette.storage import FileStorage
from colette.web import api
from colette.web.server import ColetteServer, serve


@pytest.fixture
def store(tmp_path):
    (tmp_path / "people.csv").write_text(
        dedent("""\
        name,organisation,email,active
        Alice,Org1,alice@example.com,TRUE
        Bob,Org2,bob@example.com,TRUE
        Charlie,Org1,charlie@example.com,TRUE
        Dave,Org2,dave@example.com,FALSE
        """)
    )
    return FileStorage(tmp_path)


@pytest.fixture
def store_with_round(store):
    (store.path / "round_000001.toml").write_text(
        dedent("""\
        number = 1
        date = 2026-05-01
        """)
    )
    (store.path / "solution_000001.toml").write_text(
        dedent("""\
        cost = 0
        round = 1

        [[pair]]
        primary = "Alice"
        secondary = "Bob"

        [[pair]]
        primary = "Charlie"
        secondary = "Dave"
        """)
    )
    return store


# --------------------------------------------------------------------------- #
# people
# --------------------------------------------------------------------------- #
def test_get_status(store):
    s = api.get_status(store)
    assert s["people_total"] == 4
    assert s["people_active"] == 3
    assert s["rounds_solved"] == 0
    assert s["next_round"] == 1
    assert s["next_config_exists"] is False


def test_list_people(store):
    people = api.list_people(store)
    assert [p["name"] for p in people] == ["Alice", "Bob", "Charlie", "Dave"]
    assert people[3]["active"] is False


def test_add_person(store):
    api.add_person(store, {"name": "Eve", "organisation": "Org3", "email": "e@x.com"})
    people = {p["name"]: p for p in api.list_people(store)}
    assert "Eve" in people
    assert people["Eve"]["active"] is True


def test_add_person_requires_name(store):
    with pytest.raises(api.ApiError):
        api.add_person(store, {"organisation": "x"})


def test_add_duplicate_person(store):
    with pytest.raises(api.ApiError) as e:
        api.add_person(store, {"name": "Alice"})
    assert e.value.status == 409


def test_update_person_active_and_rename(store):
    api.update_person(store, "Bob", {"active": False})
    assert {p["name"]: p["active"] for p in api.list_people(store)}["Bob"] is False

    api.update_person(store, "Bob", {"name": "Bobby"})
    names = [p["name"] for p in api.list_people(store)]
    assert "Bobby" in names and "Bob" not in names
    # ordering preserved
    assert names == ["Alice", "Bobby", "Charlie", "Dave"]


def test_delete_unpaired_person(store):
    api.delete_person(store, "Dave")
    assert "Dave" not in [p["name"] for p in api.list_people(store)]


def test_delete_paired_person_blocked(store_with_round):
    with pytest.raises(api.ApiError) as e:
        api.delete_person(store_with_round, "Alice")
    assert e.value.status == 409


# --------------------------------------------------------------------------- #
# rounds
# --------------------------------------------------------------------------- #
def test_list_and_get_round(store_with_round):
    rounds = api.list_rounds(store_with_round)
    assert len(rounds) == 1
    assert rounds[0]["number"] == 1
    assert rounds[0]["has_solution"] is True
    assert rounds[0]["num_pairs"] == 2

    detail = api.get_round(store_with_round, 1)
    assert detail["config"]["date"] == "2026-05-01"
    assert len(detail["solution"]["pairs"]) == 2


def test_create_round(store_with_round):
    result = api.create_round(store_with_round, date="2026-06-01")
    assert result["number"] == 2
    cfg = api.read_round_config(store_with_round, 2)
    assert cfg["date"] == "2026-06-01"


def test_write_round_config_roundtrip(store_with_round):
    api.create_round(store_with_round, date="2026-06-01")
    api.write_round_config(
        store_with_round,
        2,
        {
            "date": "2026-06-08",
            "notes": "hello",
            "removes": [{"name": "Charlie", "until": "2026-12-01"}, {"name": "Dave"}],
            "overrides": [{"pair": ["Alice", "Bob"], "weight": -50}],
            "costs": {},
        },
    )
    cfg = api.read_round_config(store_with_round, 2)
    assert cfg["date"] == "2026-06-08"
    assert cfg["notes"] == "hello"
    assert {r["name"] for r in cfg["removes"]} == {"Charlie", "Dave"}
    charlie = next(r for r in cfg["removes"] if r["name"] == "Charlie")
    assert charlie["until"] == "2026-12-01"
    assert cfg["overrides"][0]["pair"] == ["Alice", "Bob"]
    assert cfg["overrides"][0]["weight"] == -50

    # the round config must still load through the model layer
    people = store_with_round.load_people()
    loaded = store_with_round.load_round_config(2, people)
    assert loaded.number == 2
    assert loaded.date == datetime.date(2026, 6, 8)


def test_write_round_config_self_override_sit_out(store_with_round):
    # "Allow to sit out" is modelled as a self-pairing override; the backend
    # must accept it and round-trip it (regression for GUI feedback #2).
    api.create_round(store_with_round, date="2026-06-01")
    api.write_round_config(
        store_with_round,
        2,
        {"overrides": [{"pair": ["Charlie", "Charlie"], "weight": -50}], "costs": {}},
    )
    cfg = api.read_round_config(store_with_round, 2)
    assert cfg["overrides"] == [{"pair": ["Charlie", "Charlie"], "weight": -50}]

    # must still load through the model layer and be solvable
    people = store_with_round.load_people()
    loaded = store_with_round.load_round_config(2, people)
    assert len(loaded.overrides) == 1
    result = api.solve(store_with_round)
    assert result["round"] == 2


def test_write_round_config_unknown_person(store_with_round):
    api.create_round(store_with_round, date="2026-06-01")
    with pytest.raises(api.ApiError):
        api.write_round_config(store_with_round, 2, {"removes": [{"name": "Nobody"}]})


def test_write_round_config_invalid_until(store_with_round):
    api.create_round(store_with_round, date="2026-06-01")
    with pytest.raises(api.ApiError):
        api.write_round_config(
            store_with_round,
            2,
            {"removes": [{"name": "Charlie", "until": "soon"}]},
        )


def test_solve_creates_solution(store_with_round):
    api.create_round(store_with_round, date="2026-06-01")
    result = api.solve(store_with_round)
    assert result["round"] == 2
    assert (store_with_round.path / "solution_000002.toml").exists()
    assert (store_with_round.path / "solution_000002.csv").exists()
    assert len(api.list_rounds(store_with_round)) == 2


def test_solve_result_reports_optimal(store_with_round):
    api.create_round(store_with_round, date="2026-06-01")
    result = api.solve(store_with_round)
    # small instance solves to proven optimality
    assert result["optimal"] is True


def test_solve_accepts_max_seconds(store_with_round):
    api.create_round(store_with_round, date="2026-06-01")
    result = api.solve(store_with_round, max_seconds=5)
    assert result["round"] == 2
    # 3 active people → one pair, one sitting out
    assert len(result["pairs"]) == 1
    assert (store_with_round.path / "solution_000002.toml").exists()


def test_solve_rejects_bad_max_seconds(store_with_round):
    api.create_round(store_with_round, date="2026-06-01")
    with pytest.raises(api.ApiError):
        api.solve(store_with_round, max_seconds="soon")
    with pytest.raises(api.ApiError):
        api.solve(store_with_round, max_seconds=0)


def test_solve_regenerate(store_with_round):
    api.create_round(store_with_round, date="2026-06-01")
    api.solve(store_with_round)
    # regenerate should overwrite, not create round 3
    api.solve(store_with_round, regenerate=True)
    assert not (store_with_round.path / "solution_000003.toml").exists()


def test_solve_without_config_errors(store_with_round):
    with pytest.raises(api.ApiError):
        api.solve(store_with_round)


# --------------------------------------------------------------------------- #
# email + history
# --------------------------------------------------------------------------- #
def test_preview_emails_without_templates(store_with_round):
    with pytest.raises(api.ApiError):
        api.preview_emails(store_with_round, 1)


def test_preview_emails_without_config_errors(store):
    # a solution can exist (csv) without a round config; rendering must raise a
    # clean ApiError, not a bare FileNotFoundError (regression for csv-only rounds)
    templates = store.path / "templates"
    templates.mkdir()
    (templates / "subject.txt").write_text("S")
    (templates / "body.html").write_text("<p>{{ primary.name }}</p>")
    (store.path / "solution_000001.csv").write_text("primary,secondary\nAlice,Bob\n")
    with pytest.raises(api.ApiError):
        api.preview_emails(store, 1)


def test_preview_emails(store_with_round):
    templates = store_with_round.path / "templates"
    templates.mkdir()
    (templates / "subject.txt").write_text("Round {{ round_config.number }}")
    (templates / "body.html").write_text(
        "<html><body>Hi {{ primary.name }} and {{ secondary.name }}</body></html>"
    )
    result = api.preview_emails(store_with_round, 1)
    assert len(result["messages"]) == 2
    subjects = {m["subject"] for m in result["messages"]}
    assert subjects == {"Round 1"}
    assert all(len(m["to"]) == 2 for m in result["messages"])


def test_templates_roundtrip(store_with_round):
    assert api.get_templates(store_with_round) == {
        "subject": "",
        "body": "",
        "has_subject": False,
        "has_body": False,
    }
    saved = api.save_templates(
        store_with_round,
        {"subject": "Hi {{ primary.name }}", "body": "<p>hello</p>"},
    )
    assert saved["has_subject"] and saved["has_body"]
    assert (store_with_round.path / "templates" / "subject.txt").read_text() == (
        "Hi {{ primary.name }}"
    )
    again = api.get_templates(store_with_round)
    assert again["body"] == "<p>hello</p>"


def test_save_templates_requires_content(store_with_round):
    with pytest.raises(api.ApiError):
        api.save_templates(store_with_round, {})


def test_preview_template_renders_with_example_data():
    res = api.preview_template(
        "Round {{ round_config.number }}",
        "<p>Hi {{ primary.name }} and {{ secondary.name }}</p>",
    )
    assert res["error"] is None
    assert res["subject"] == "Round 7"
    assert "Alex Taylor" in res["body"]
    assert "Sam Rivera" in res["body"]
    assert [r["name"] for r in res["to"]] == ["Alex Taylor", "Sam Rivera"]


def test_preview_template_reports_error_without_raising():
    res = api.preview_template("ok", "{% bad jinja %}")
    assert res["error"]  # non-empty error message
    # must not raise — the editor shows the error inline while typing


def test_display_caviats_hides_same_role_and_humanizes():
    raw = [
        "are in the same organisation",
        "were paired less than 3 rounds ago",
        "were the same role last round",
        "override values 1000",
    ]
    shown = api._display_caviats(raw)
    assert "same role" not in " ".join(shown)  # dropped
    assert "in the same organisation" in shown
    assert "paired less than 3 rounds ago" in shown
    assert "nudged by an override" in shown
    # no leading "are "/"were " left, and no raw weight number leaked
    assert all(not c.startswith(("are ", "were ")) for c in shown)
    assert not any("1000" in c for c in shown)


def test_get_history_includes_round_dates(store_with_round):
    h = api.get_history(store_with_round)
    # round 1 has a config with a date; it should appear in the map
    assert h["round_dates"].get("1") == "2026-05-01"


def test_get_history(store_with_round):
    # add a second round repeating Alice/Bob
    (store_with_round.path / "solution_000002.toml").write_text(
        dedent("""\
        cost = 0
        round = 2

        [[pair]]
        primary = "Alice"
        secondary = "Bob"
        """)
    )
    h = api.get_history(store_with_round)
    assert h["rounds_count"] == 2
    repeat = next(r for r in h["repeats"] if set(r["pair"]) == {"Alice", "Bob"})
    assert repeat["count"] == 2
    assert repeat["rounds"] == [1, 2]
    assert {p["partner"] for p in h["partners"]["Alice"]} == {"Bob"}


# --------------------------------------------------------------------------- #
# HTTP integration
# --------------------------------------------------------------------------- #
@pytest.fixture
def live_server(store_with_round):
    server = ColetteServer(("127.0.0.1", 0), store_with_round.path)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()


def _get(url):
    with closing(urllib.request.urlopen(url)) as resp:
        return resp.status, resp.read()


def test_http_status_endpoint(live_server):
    status, body = _get(f"{live_server}/api/status")
    assert status == 200
    assert json.loads(body)["people_total"] == 4


def test_http_serves_index(live_server):
    status, body = _get(f"{live_server}/")
    assert status == 200
    assert b"<title>Colette" in body


def test_http_serves_static_js(live_server):
    status, body = _get(f"{live_server}/app.js")
    assert status == 200
    assert b"Colette web GUI" in body


def test_http_post_create_round(live_server):
    req = urllib.request.Request(
        f"{live_server}/api/rounds",
        data=json.dumps({"date": "2026-06-01"}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with closing(urllib.request.urlopen(req)) as resp:
        assert resp.status == 201
        assert json.loads(resp.read())["number"] == 2


def test_http_unknown_api_404(live_server):
    with pytest.raises(urllib.error.HTTPError) as e:
        _get(f"{live_server}/api/nope")
    assert e.value.code == 404


# --------------------------------------------------------------------------- #
# data integrity — make absolutely sure edits never corrupt existing data
# --------------------------------------------------------------------------- #
def _people_snapshot(store):
    """All people as plain comparable dicts, keyed by name."""
    return {
        name: {
            "organisation": p.organisation,
            "email": p.email,
            "active": p.active,
        }
        for name, p in store.load_people().items()
    }


def test_add_person_preserves_all_others(store):
    before = _people_snapshot(store)
    api.add_person(store, {"name": "Eve", "organisation": "Org3", "email": "e@x.com"})
    after = _people_snapshot(store)
    # every original person is byte-for-byte the same
    for name, record in before.items():
        assert after[name] == record
    assert after["Eve"] == {
        "organisation": "Org3",
        "email": "e@x.com",
        "active": True,
    }


def test_update_person_only_changes_target(store):
    before = _people_snapshot(store)
    api.update_person(store, "Bob", {"organisation": "Changed"})
    after = _people_snapshot(store)
    for name in ("Alice", "Charlie", "Dave"):
        assert after[name] == before[name]
    assert after["Bob"]["organisation"] == "Changed"
    assert after["Bob"]["email"] == before["Bob"]["email"]


def test_add_first_person_creates_people_csv(tmp_path):
    fresh = FileStorage(tmp_path)
    assert not (tmp_path / "people.csv").exists()
    api.add_person(fresh, {"name": "Alice", "organisation": "Org", "email": "a@x"})
    assert (tmp_path / "people.csv").exists()
    assert list(fresh.load_people()) == ["Alice"]


# --------------------------------------------------------------------------- #
# new / empty working directory
# --------------------------------------------------------------------------- #
def test_empty_directory_status_and_lists(tmp_path):
    fresh = FileStorage(tmp_path)
    status = api.get_status(fresh)
    assert status["people_total"] == 0
    assert status["rounds_solved"] == 0
    assert status["next_round"] == 1
    assert status["next_config_exists"] is False
    assert status["has_templates"] is False
    # the list endpoints must not error on a brand-new directory
    assert api.list_people(fresh) == []
    assert api.list_rounds(fresh) == []
    assert api.get_history(fresh)["rounds_count"] == 0
    assert api.get_templates(fresh)["subject"] == ""


def test_list_people_empty_when_no_file(tmp_path):
    # regression: this used to raise FileNotFoundError
    assert api.list_people(FileStorage(tmp_path)) == []


def test_add_person_into_nonexistent_directory(tmp_path):
    target = tmp_path / "brand" / "new" / "dir"
    fresh = FileStorage(target)
    api.add_person(fresh, {"name": "Alice", "organisation": "Org", "email": "a@x"})
    assert (target / "people.csv").exists()
    assert list(fresh.load_people()) == ["Alice"]


def test_save_templates_into_nonexistent_directory(tmp_path):
    fresh = FileStorage(tmp_path / "fresh")
    api.save_templates(fresh, {"subject": "Hi", "body": "<p>x</p>"})
    assert (tmp_path / "fresh" / "templates" / "subject.txt").exists()


def test_from_scratch_flow(tmp_path):
    # full first-time journey: empty dir → add people → create round → solve
    fresh = FileStorage(tmp_path)
    for name in ("Alice", "Bob", "Charlie", "Dave"):
        api.add_person(
            fresh, {"name": name, "organisation": "Org", "email": f"{name}@x"}
        )
    api.create_round(fresh, date="2026-06-01")
    assert (tmp_path / "round_000001.toml").exists()
    result = api.solve(fresh)
    assert result["round"] == 1
    assert len(result["pairs"]) == 2
    assert api.get_status(fresh)["rounds_solved"] == 1


def test_create_round_without_people_errors(tmp_path):
    with pytest.raises(api.ApiError):
        api.create_round(FileStorage(tmp_path))


# --------------------------------------------------------------------------- #
# bulk import (setting up a new directory)
# --------------------------------------------------------------------------- #
def test_bulk_import_into_empty_directory(tmp_path):
    fresh = FileStorage(tmp_path)
    result = api.add_people_bulk(
        fresh,
        "Alice Smith, Engineering, alice@example.com\nBob Jones, Sales\nCharlie Day",
    )
    assert result["added"] == 3
    assert result["skipped"] == 0
    people = fresh.load_people()
    assert list(people) == ["Alice Smith", "Bob Jones", "Charlie Day"]
    assert people["Alice Smith"].organisation == "Engineering"
    assert people["Alice Smith"].email == "alice@example.com"
    assert people["Charlie Day"].organisation == ""
    assert people["Bob Jones"].active is True


def test_bulk_import_skips_existing_and_duplicates(store):
    result = api.add_people_bulk(store, "Alice, X\nEve, New\nEve, Again")
    assert result["added"] == 1  # only Eve once
    assert result["skipped"] == 2  # existing Alice + duplicate Eve
    # existing Alice must be untouched (not overwritten with org "X")
    assert store.load_people()["Alice"].organisation == "Org1"


def test_bulk_import_ignores_header_and_blank_lines(tmp_path):
    fresh = FileStorage(tmp_path)
    result = api.add_people_bulk(fresh, "name,organisation,email\n\nAlice,Org\n\nBob\n")
    assert result["added"] == 2
    assert list(fresh.load_people()) == ["Alice", "Bob"]


def test_bulk_import_quoted_comma_name(tmp_path):
    fresh = FileStorage(tmp_path)
    api.add_people_bulk(fresh, '"Smith, AJ", Sales EU, aj@example.com')
    people = fresh.load_people()
    assert "Smith, AJ" in people
    assert people["Smith, AJ"].organisation == "Sales EU"


def test_bulk_import_empty_text_errors(tmp_path):
    with pytest.raises(api.ApiError):
        api.add_people_bulk(FileStorage(tmp_path), "   \n  ")


def test_update_unknown_person_404(store):
    with pytest.raises(api.ApiError) as e:
        api.update_person(store, "Ghost", {"organisation": "x"})
    assert e.value.status == 404


def test_delete_unknown_person_404(store):
    with pytest.raises(api.ApiError) as e:
        api.delete_person(store, "Ghost")
    assert e.value.status == 404


def test_delete_person_referenced_in_override_blocked(store):
    (store.path / "round_000001.toml").write_text(
        dedent("""\
        number = 1
        date = 2026-05-01

        [[override]]
        pair = ["Alice", "Bob"]
        weight = -100
        """)
    )
    before = (store.path / "people.csv").read_text()
    with pytest.raises(api.ApiError) as e:
        api.delete_person(store, "Bob")
    assert e.value.status == 409
    assert (store.path / "people.csv").read_text() == before


def test_delete_person_referenced_in_config_blocked(store):
    # Dave is unpaired (no solutions) but listed in a future round's config —
    # deleting would orphan that reference, so it must be refused.
    (store.path / "round_000001.toml").write_text(
        dedent("""\
        number = 1
        date = 2026-05-01

        [[remove]]
        name = "Dave"
        until = 2027-01-01
        """)
    )
    before = (store.path / "people.csv").read_text()
    with pytest.raises(api.ApiError) as e:
        api.delete_person(store, "Dave")
    assert e.value.status == 409
    assert (store.path / "people.csv").read_text() == before


def test_delete_person_preserves_all_others(store):
    before = _people_snapshot(store)
    api.delete_person(store, "Dave")
    after = _people_snapshot(store)
    assert "Dave" not in after
    for name in ("Alice", "Bob", "Charlie"):
        assert after[name] == before[name]


def test_people_csv_survives_special_characters(store):
    # Commas, quotes and unicode must round-trip exactly — a naive CSV writer
    # would shift columns and silently corrupt every following field.
    tricky = {
        "name": 'O\'Brien, "Bob"',
        "organisation": "R&D, Eastern Europe",
        "email": "bøb@example.com",
    }
    api.add_person(store, tricky)
    reloaded = store.load_people()
    assert tricky["name"] in reloaded
    person = reloaded[tricky["name"]]
    assert person.organisation == "R&D, Eastern Europe"
    assert person.email == "bøb@example.com"
    # the other people must be untouched
    assert {"Alice", "Bob", "Charlie", "Dave"} <= set(reloaded)


def test_active_flag_roundtrips_both_directions(store):
    api.update_person(store, "Dave", {"active": True})
    assert store.load_people()["Dave"].active is True
    api.update_person(store, "Alice", {"active": False})
    assert store.load_people()["Alice"].active is False


def test_rename_collision_rejected_and_file_unchanged(store):
    before = (store.path / "people.csv").read_text()
    with pytest.raises(api.ApiError) as e:
        api.update_person(store, "Bob", {"name": "Alice"})
    assert e.value.status == 409
    assert (store.path / "people.csv").read_text() == before


def test_add_duplicate_does_not_modify_file(store):
    before = (store.path / "people.csv").read_text()
    with pytest.raises(api.ApiError):
        api.add_person(store, {"name": "Alice"})
    assert (store.path / "people.csv").read_text() == before


def test_write_round_config_preserves_comments_on_unchanged_blocks(store):
    # Regression: editing the date must not wipe a human note on a removal.
    (store.path / "round_000001.toml").write_text(
        dedent("""\
        number = 1
        date = 2026-05-01

        [[remove]]
        # on parental leave
        name = "Dave"
        until = 2027-01-01
        """)
    )
    api.write_round_config(
        store,
        1,
        {
            "date": "2026-05-08",
            "removes": [{"name": "Dave", "until": "2027-01-01"}],
        },
    )
    text = (store.path / "round_000001.toml").read_text()
    assert "# on parental leave" in text
    assert "2026-05-08" in text
    cfg = api.read_round_config(store, 1)
    assert cfg["removes"] == [{"name": "Dave", "until": "2027-01-01"}]


def test_write_round_config_preserves_unknown_keys_and_costs(store):
    (store.path / "round_000001.toml").write_text(
        dedent("""\
        number = 1
        date = 2026-05-01
        cost_of_not_pairing = 1000
        custom_extra = "keep me"
        """)
    )
    # client sends no costs and no custom key — both must survive
    api.write_round_config(store, 1, {"date": "2026-05-08"})
    text = (store.path / "round_000001.toml").read_text()
    assert 'custom_extra = "keep me"' in text
    assert api.read_round_config(store, 1)["costs"]["cost_of_not_pairing"] == 1000


def test_write_round_config_rejected_edit_leaves_file_intact(store):
    (store.path / "round_000001.toml").write_text(
        dedent("""\
        number = 1
        date = 2026-05-01
        """)
    )
    before = (store.path / "round_000001.toml").read_text()
    with pytest.raises(api.ApiError):
        api.write_round_config(store, 1, {"removes": [{"name": "Ghost"}]})
    assert (store.path / "round_000001.toml").read_text() == before


def test_write_round_config_full_feature_roundtrip_and_solves(store):
    (store.path / "round_000001.toml").write_text("number = 1\ndate = 2026-05-01\n")
    api.write_round_config(
        store,
        1,
        {
            "date": "2026-05-08",
            "notes": "monthly",
            "removes": [
                {"name": "Dave", "until": 5},
                {"name": "Charlie", "until": "2026-12-01"},
            ],
            "overrides": [
                {"pair": ["Alice", "Bob"], "weight": -100},
                {"pair": ["Alice", "Alice"], "weight": -900},
            ],
            "costs": {"cost_of_not_pairing": 1000},
        },
    )
    cfg = api.read_round_config(store, 1)
    assert cfg["notes"] == "monthly"
    dave = next(r for r in cfg["removes"] if r["name"] == "Dave")
    assert dave["until"] == 5
    charlie = next(r for r in cfg["removes"] if r["name"] == "Charlie")
    assert charlie["until"] == "2026-12-01"
    assert cfg["costs"]["cost_of_not_pairing"] == 1000
    # must load through the model and be solvable
    people = store.load_people()
    store.load_round_config(1, people)
    result = api.solve(store)
    assert result["round"] == 1


def test_solve_does_not_touch_people_or_config(store):
    (store.path / "round_000001.toml").write_text("number = 1\ndate = 2026-05-01\n")
    people_before = (store.path / "people.csv").read_text()
    config_before = (store.path / "round_000001.toml").read_text()
    api.solve(store)
    assert (store.path / "people.csv").read_text() == people_before
    assert (store.path / "round_000001.toml").read_text() == config_before


def test_templates_survive_special_characters(store):
    body = "<p>Hi {{ primary.name }} — café ☕</p>\n<p>Line two, with comma</p>"
    api.save_templates(store, {"subject": "Røund {{ n }}", "body": body})
    again = api.get_templates(store)
    assert again["subject"] == "Røund {{ n }}"
    assert again["body"] == body


# --------------------------------------------------------------------------- #
# renaming someone with history
# --------------------------------------------------------------------------- #
def test_rename_updates_rounds_and_solutions(store_with_round):
    store = store_with_round
    config = store.path / "round_000002.toml"
    config.write_text(
        dedent("""\
        number = 2
        date = 2026-06-01

        [[remove]]
        name = "Alice" # on leave
        until = 3

        [[override]]
        pair = ["Bob", "Alice"]
        weight = 10
        """)
    )
    csv_copy = store.path / "solution_000001.csv"
    csv_copy.write_text("primary,secondary,caviets\nAlice,Bob,\nCharlie,Dave,\n")

    api.update_person(store, "Alice", {"name": "Lee, Alicia"})

    pairs = api.get_round(store, 1)["solution"]["pairs"]
    assert pairs[1]["primary"]["name"] == "Lee, Alicia"
    assert csv_copy.read_text() == (
        'primary,secondary,caviets\n"Lee, Alicia",Bob,\nCharlie,Dave,\n'
    )
    assert "# on leave" in config.read_text()
    cfg = api.read_round_config(store, 2)
    assert cfg["removes"][0]["name"] == "Lee, Alicia"
    assert cfg["overrides"][0]["pair"] == ["Bob", "Lee, Alicia"]
    # and the round still loads and solves with the new name
    assert api.solve(store)["round"] == 2


def test_edit_without_rename_leaves_history_alone(store_with_round):
    solution = store_with_round.path / "solution_000001.toml"
    before = solution.read_text()
    api.update_person(store_with_round, "Alice", {"organisation": "Org9"})
    assert solution.read_text() == before


def test_rename_rejected_if_a_file_is_invalid(store_with_round):
    path = store_with_round.path
    (path / "round_000002.toml").write_text("not toml [")
    before = {f: f.read_bytes() for f in path.iterdir()}
    with pytest.raises(api.ApiError, match="round_000002.toml"):
        api.update_person(store_with_round, "Alice", {"name": "Alicia"})
    assert {f: f.read_bytes() for f in path.iterdir()} == before


@pytest.mark.parametrize("fail_at", [1, 2])
def test_failed_rename_is_rolled_back(store_with_round, monkeypatch, fail_at):
    path = store_with_round.path
    before = {f: f.read_bytes() for f in path.iterdir()}
    replace = os.replace
    calls = []

    def fail_once(src, dst):
        calls.append(dst)
        if len(calls) == fail_at:
            raise OSError("no")
        replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_once)
    with pytest.raises(OSError):
        api.update_person(store_with_round, "Alice", {"name": "Alicia"})
    assert {f: f.read_bytes() for f in path.iterdir()} == before


def test_disk_full_during_rename_changes_nothing(store_with_round, monkeypatch):
    path = store_with_round.path
    before = {f: f.read_bytes() for f in path.iterdir()}
    write_text = Path.write_text
    written = []

    def full(self, data, *args, **kwargs):
        if written:
            write_text(self, "")  # truncated, then no space
            raise OSError("disk full")
        written.append(self)
        return write_text(self, data, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", full)
    with pytest.raises(OSError):
        api.update_person(store_with_round, "Alice", {"name": "Alicia"})
    assert {f: f.read_bytes() for f in path.iterdir()} == before


def test_rename_leaves_no_working_files(store_with_round):
    path = store_with_round.path
    before = {f.name for f in path.iterdir()}
    api.update_person(store_with_round, "Alice", {"name": "Alicia"})
    assert {f.name for f in path.iterdir()} == before


@pytest.mark.parametrize("change", ["rename", "delete"])
def test_person_changed_while_solving(store, monkeypatch, change):
    (store.path / "round_000001.toml").write_text("number = 1\ndate = 2026-05-01\n")
    solve_round = api.solver.solve_round

    def slow_solve(*args, **kwargs):
        solution = solve_round(*args, **kwargs)
        # from another thread, as in the server: solving mustn't hold the lock
        if change == "rename":
            target, args = api.update_person, (store, "Alice", {"name": "Alicia"})
        else:
            target, args = api.delete_person, (store, "Alice")
        thread = threading.Thread(target=target, args=args, daemon=True)
        thread.start()
        thread.join(timeout=10)
        assert not thread.is_alive()
        return solution

    monkeypatch.setattr(api.solver, "solve_round", slow_solve)
    with pytest.raises(api.ApiError, match="Alice was renamed or deleted") as e:
        api.solve(store)
    assert e.value.status == 409
    assert not list(store.path.glob("solution_*"))
    monkeypatch.undo()
    assert api.solve(store)["round"] == 1


# --------------------------------------------------------------------------- #
# requests from elsewhere
# --------------------------------------------------------------------------- #
def _status(url, headers, data=None):
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with closing(urllib.request.urlopen(req)) as resp:
            return resp.status
    except urllib.error.HTTPError as e:
        with closing(e):
            return e.code


@pytest.mark.parametrize(
    "headers, expected",
    [
        ({}, 200),
        ({"Host": "localhost:8080"}, 200),
        ({"Host": "192.168.1.5:8080"}, 200),
        ({"Host": "localhost:8080", "Origin": "http://localhost:8080"}, 200),
        ({"Host": "other.example"}, 403),
        ({"Host": "other.example", "Origin": "http://other.example"}, 403),
        ({"Origin": "http://other.example"}, 403),
        ({"Origin": "null"}, 403),
        ({"Host": "localhost:8080", "Origin": "http://localhost:3000"}, 403),
    ],
)
def test_requests_from_other_sites_are_refused(live_server, headers, expected):
    json_type = {"Content-Type": "application/json"}
    preview = f"{live_server}/api/templates/preview"
    assert _status(f"{live_server}/api/people", headers) == expected
    assert _status(preview, headers | json_type, b"{}") == expected


def test_names_for_this_computer_are_allowed(tmp_path, monkeypatch):
    monkeypatch.setattr(socket, "gethostname", lambda: "Box.example.org")
    with closing(socket.socket()) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = ColetteServer(("127.0.0.1", port), tmp_path, ["Coffee.lan"])
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{port}/api/people"
    try:
        for host in ("box", "box.local", "BOX.example.org", "coffee.lan", "box.local."):
            assert _status(url, {"Host": f"{host}:{port}"}) == 200, host
        for host in ("other.example", "box.other.example", "local"):
            assert _status(url, {"Host": f"{host}:{port}"}) == 403, host
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("content_type", ["text/plain", ""])
def test_body_must_be_declared_as_json(live_server, content_type):
    url = f"{live_server}/api/templates/preview"
    assert _status(url, {"Content-Type": content_type}, b"{}") == 415


def test_template_preview_is_sandboxed():
    result = api.preview_template("", "{{ cycler.__init__.__globals__ }}")
    assert "unsafe" in result["error"]
    assert result["body"] == ""


# --------------------------------------------------------------------------- #
# making changes over HTTP, as the page does
# --------------------------------------------------------------------------- #
@pytest.fixture
def call(live_server):
    def call(method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        headers = {} if body is None else {"Content-Type": "application/json"}
        req = urllib.request.Request(
            f"{live_server}/api/{path}", data=data, headers=headers, method=method
        )
        try:
            with closing(urllib.request.urlopen(req)) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            with closing(e):
                return e.code, json.loads(e.read())

    return call


@pytest.mark.parametrize("name", ["Eve", "Zoë Smith", "R&D/Ops?", "100%"])
def test_http_person_lifecycle(call, name):
    path = "people/" + urllib.parse.quote(name, safe="")
    assert call("POST", "people", {"name": name, "email": "e@x.com"})[0] == 201
    assert call("POST", "people", {"name": name})[0] == 409

    status, person = call("PUT", path, {"organisation": "Org9", "active": False})
    assert (status, person["name"], person["organisation"]) == (200, name, "Org9")
    assert person["active"] is False
    assert person["email"] == "e@x.com"
    assert person in call("GET", "people")[1]

    assert call("DELETE", path) == (200, {"deleted": name})
    assert person not in call("GET", "people")[1]
    assert call("DELETE", path)[0] == 404


def test_http_import_people(call):
    status, result = call("POST", "people/import", {"text": "Eve, Org3\nAlice\n"})
    assert (status, result["added"], result["skipped"]) == (200, 1, 1)
    assert "Eve" in [p["name"] for p in call("GET", "people")[1]]


def test_http_delete_refused_for_someone_with_history(call):
    status, result = call("DELETE", "people/Alice")
    assert status == 409
    assert "inactive" in result["error"]
    assert "Alice" in [p["name"] for p in call("GET", "people")[1]]


def test_http_round_lifecycle(call):
    status, created = call("POST", "rounds", {"date": "2026-06-01"})
    assert (status, created["number"]) == (201, 2)
    assert call("POST", "rounds", {"date": "2026-06-01"})[0] == 409

    # Alice sits out, leaving Bob and Charlie
    config = {
        "date": "2026-06-08",
        "removes": [{"name": "Alice", "until": 3}],
        "overrides": [{"pair": ["Bob", "Charlie"], "weight": -5}],
    }
    status, saved = call("PUT", "rounds/2/config", config)
    assert status == 200
    assert saved["date"] == "2026-06-08"
    assert saved["removes"] == config["removes"]
    assert saved["overrides"] == config["overrides"]

    status, solution = call("POST", "rounds/solve", {})
    assert (status, solution["round"]) == (200, 2)
    (pair,) = solution["pairs"]
    names = {pair["primary"]["name"], pair["secondary"]["name"]}
    assert names == {"Bob", "Charlie"}

    status, again = call("POST", "rounds/solve", {"regenerate": True})
    assert (status, again["round"]) == (200, 2)
    assert call("GET", "rounds/2")[1]["solution"]["round"] == 2
    assert [r["number"] for r in call("GET", "rounds")[1]] == [1, 2]
    assert call("GET", "history")[1]["rounds_count"] == 2


def test_http_templates_and_email_preview(call):
    assert call("GET", "rounds/1/emails")[0] == 400  # no templates yet

    templates = {"subject": "Coffee", "body": "Hi {{ primary.name }} ☕"}
    assert call("PUT", "templates", templates)[0] == 200
    saved = call("GET", "templates")[1]
    assert {k: saved[k] for k in templates} == templates

    status, emails = call("GET", "rounds/1/emails")
    assert status == 200
    assert "Hi Alice ☕" in [m["body"] for m in emails["messages"]]


@pytest.mark.parametrize(
    "method, path, body, status",
    [
        ("PUT", "rounds/1/config", {"date": "soon"}, 400),
        ("PUT", "rounds/99/config", {}, 404),
        ("PUT", "people/Nobody", {}, 404),
        ("POST", "rounds/solve", {"max_seconds": "ages"}, 400),
        ("GET", "nothing", None, 404),
        ("DELETE", "rounds", None, 404),
    ],
)
def test_http_errors(call, method, path, body, status):
    actual, result = call(method, path, body)
    assert actual == status
    assert result["error"]


def test_http_invalid_json(live_server):
    headers = {"Content-Type": "application/json"}
    assert _status(f"{live_server}/api/people", headers, b"{oops") == 400


@pytest.mark.parametrize("open_browser", [True, False])
def test_serve_until_interrupted(tmp_path, monkeypatch, capsys, open_browser):
    opened = []
    monkeypatch.setattr(webbrowser, "open", opened.append)

    def interrupted(self):
        raise KeyboardInterrupt

    monkeypatch.setattr(ColetteServer, "serve_forever", interrupted)
    serve(tmp_path, port=0, open_browser=open_browser)

    out = capsys.readouterr().out
    assert "Shutting down" in out
    assert len(opened) == open_browser
    assert all(url in out for url in opened)
