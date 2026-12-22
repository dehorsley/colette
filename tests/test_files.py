import locale

import pytest

from colette import files
from colette.__main__ import new_round_config, pair_from_path
from colette.email import template_environment
from colette.models import Person
from colette.storage import FileStorage
from colette.web import api

PEOPLE = "name,organisation,email,active\nZoë,Org1,z@example.com,1\nBob,Org2,b@example.com,1\n"


@pytest.fixture(params=["cp1252", "utf-8"])
def default_encoding(request, monkeypatch):
    """Pretend that this is the computer's default encoding."""
    monkeypatch.setattr(locale, "getpreferredencoding", lambda *args: request.param)
    return request.param


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_reads_utf8_whatever_the_default(tmp_path, default_encoding, encoding):
    path = tmp_path / "file.txt"
    path.write_bytes("Zoë ☕\r\nBob\rCat\n".encode(encoding))
    assert files.read_text(path) == "Zoë ☕\nBob\nCat\n"


def test_reads_older_windows_files(tmp_path, monkeypatch):
    monkeypatch.setattr(locale, "getpreferredencoding", lambda *args: "cp1252")
    path = tmp_path / "file.txt"
    path.write_bytes("Zoë".encode("cp1252"))
    assert files.read_text(path) == "Zoë"


def test_unreadable_file_is_named(tmp_path, monkeypatch):
    monkeypatch.setattr(locale, "getpreferredencoding", lambda *args: "utf-8")
    path = tmp_path / "people.csv"
    path.write_bytes("Zoë".encode("cp1252"))
    with pytest.raises(ValueError, match="people.csv.*UTF-8"):
        files.read_text(path)


def test_only_non_ascii_csv_files_get_a_byte_order_mark(tmp_path):
    bom = b"\xef\xbb\xbf"
    for name, text, expected in [
        ("a.csv", "Zoë", bom + "Zoë".encode()),
        ("b.csv", "Zoe", b"Zoe"),
        ("c.toml", "Zoë ☕", "Zoë ☕".encode()),
    ]:
        files.write_text(tmp_path / name, text)
        assert (tmp_path / name).read_bytes() == expected


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "cp1252"])
def test_whole_round_with_accented_names(tmp_path, monkeypatch, encoding):
    monkeypatch.setattr(locale, "getpreferredencoding", lambda *args: "cp1252")
    (tmp_path / "people.csv").write_bytes(PEOPLE.encode(encoding))
    (tmp_path / "templates").mkdir()
    for name in ("subject.txt", "body.html"):
        (tmp_path / "templates" / name).write_bytes("Café {{ x }}".encode(encoding))

    new_round_config(tmp_path, "2026-01-01")
    pair_from_path(tmp_path)
    store = FileStorage(tmp_path)
    api.update_person(store, "Zoë", {"name": "Łucja"})

    assert set(store.load_people()) == {"Łucja", "Bob"}
    (solution,) = store.load_solutions(store.load_people())
    names = {p.name for pair in solution.pairs for p in (pair.primary, pair.secondary)}
    assert names == {"Łucja", "Bob"}
    assert "Łucja" in (tmp_path / "solution_000001.toml").read_text(encoding="utf-8")
    # the CSV copy is readable on its own too
    (tmp_path / "solution_000001.toml").unlink()
    assert store.load_solutions(store.load_people())
    # and every file is now UTF-8, with the mark Excel needs on the CSV files
    for path in tmp_path.glob("*.csv"):
        assert path.read_bytes().startswith(b"\xef\xbb\xbf")

    template = template_environment(tmp_path / "templates").get_template("body.html")
    assert template.render(x="☕") == "Café ☕"
    assert api.get_templates(store)["body"] == "Café {{ x }}"


def test_people_file_from_excel(tmp_path):
    (tmp_path / "people.csv").write_bytes(b"\xef\xbb\xbf" + PEOPLE.encode())
    people = FileStorage(tmp_path).load_people()
    assert people["Zoë"] == Person("Zoë", "Org1", True, "z@example.com")
