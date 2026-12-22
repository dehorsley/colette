"""Tests of the web GUI's JavaScript, run in a real browser.

They use Playwright's Chromium (``uv run playwright install chromium``) or, if
that isn't installed, Google Chrome. With neither they are skipped, except in CI.
"""

import json
import os
import threading

import pytest

from colette.storage import FileStorage
from colette.web.server import ColetteServer

sync_api = pytest.importorskip("playwright.sync_api")
expect = sync_api.expect

NAMES = ["Ann", "Bob", "Cat", "Dan", "Eve", "Fay"]


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as p:
        browser = None
        for channel in (None, "chrome"):
            try:
                browser = p.chromium.launch(channel=channel)
                break
            except sync_api.Error as e:
                error = e
        if browser is None:
            if os.environ.get("CI"):
                raise error
            pytest.skip("no browser; run `uv run playwright install chromium`")
        yield browser
        browser.close()


@pytest.fixture
def store(tmp_path):
    """Six people, one round already paired and the next one set up."""
    people = "".join(f"{n},Org {n},{n.lower()}@example.com,true\n" for n in NAMES)
    (tmp_path / "people.csv").write_text("name,organisation,email,active\n" + people)
    (tmp_path / "round_000001.toml").write_text("number = 1\ndate = 2026-05-01\n")
    (tmp_path / "round_000002.toml").write_text("number = 2\ndate = 2026-06-01\n")
    pairs = "".join(
        f'\n[[pair]]\nprimary = "{a}"\nsecondary = "{b}"\n'
        for a, b in zip(NAMES[::2], NAMES[1::2])
    )
    (tmp_path / "solution_000001.toml").write_text(
        "cost = 0\nround = 1\noptimal = false\n" + pairs
    )
    return FileStorage(tmp_path)


@pytest.fixture
def page(browser, store):
    server = ColetteServer(("127.0.0.1", 0), store.path)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    context = browser.new_context(
        base_url=f"http://127.0.0.1:{server.server_address[1]}"
    )
    context.set_default_timeout(15_000)
    page = context.new_page()
    errors = []
    page.on("pageerror", errors.append)
    yield page
    context.close()
    server.shutdown()
    server.server_close()
    assert errors == []


@pytest.fixture
def dialogs(page):
    """Answer every dialog with ``dialogs.accept``, and record what was asked."""

    class Dialogs(list):
        accept = False

    seen = Dialogs()

    def answer(dialog):
        seen.append((dialog.type, dialog.message))
        dialog.accept() if seen.accept else dialog.dismiss()

    page.on("dialog", answer)
    return seen


def open_tab(page, name):
    page.locator("#tabs").get_by_role("button", name=name).click()


def expect_page(page, tab, heading):
    expect(page.locator(".tab.active")).to_have_text(tab)
    expect(page.locator("#main h2").first).to_contain_text(heading)


def remove_person(page, name):
    page.locator("#rm-name").fill(name)
    page.locator("#rm-add").click()
    expect(page.locator(".dirty-hint")).to_be_visible()


def hold(page, url):
    """Hold back requests to ``url``; returns the list of those waiting."""
    held = []
    page.route(url, held.append)
    return held


def wait_for(page, held):
    for _ in range(300):
        if held:
            return held[0]
        page.wait_for_timeout(20)
    raise AssertionError("the request was never made")


def release(page, route):
    """Let a held request finish, and give the page time to act on the reply."""
    with page.expect_response(route.request.url):
        route.continue_()
    page.wait_for_timeout(300)


def names_in(store, n):
    people = store.load_people()
    solution = next(s for s in store.load_solutions(people) if s.round == n)
    return {p.name for pair in solution.pairs for p in (pair.primary, pair.secondary)}


def toml(value):
    return json.dumps(value)  # the same syntax, for numbers and strings


def config(store, n):
    return (store.path / f"round_{n:06d}.toml").read_text()


@pytest.mark.parametrize(
    "tab, heading",
    [
        ("Overview", "Overview"),
        ("People", "People"),
        ("Rounds", "Rounds"),
        ("Email", "Email templates"),
        ("History", "History"),
    ],
)
def test_tabs(page, tab, heading):
    page.goto("/#/round/1")
    expect_page(page, "Rounds", "Round 1")
    open_tab(page, tab)
    expect_page(page, tab, heading)


# --------------------------------------------------------------------------- #
# unsaved round settings are used when generating
# --------------------------------------------------------------------------- #
def test_generate_uses_unsaved_settings(page, store):
    page.goto("/#/round/2")
    remove_person(page, "Ann")
    page.get_by_role("button", name="Generate pairings").click()

    expect(page.locator(".pair").first).to_be_visible()
    expect(page.locator(".chips").first).to_contain_text("Ann")
    expect(page.locator(".dirty-hint")).to_be_hidden()
    assert "Ann" not in names_in(store, 2)
    assert 'name = "Ann"' in config(store, 2)


def test_generate_without_changes_leaves_the_file_alone(page, store):
    before = config(store, 2)
    page.goto("/#/round/2")
    page.get_by_role("button", name="Generate pairings").click()
    expect(page.locator(".pair")).to_have_count(3)
    assert config(store, 2) == before


def test_generate_keeps_settings_if_solving_fails(page, store):
    page.route("**/api/rounds/solve", lambda r: r.abort())
    page.goto("/#/round/2")
    remove_person(page, "Ann")
    page.get_by_role("button", name="Generate pairings").click()

    expect(page.locator("#toast.error")).to_be_visible()
    expect(page.locator(".chips").first).to_contain_text("Ann")
    expect(page.locator(".dirty-hint")).to_be_hidden()  # they were saved
    expect(page.get_by_role("button", name="Generate pairings")).to_be_enabled()
    assert 'name = "Ann"' in config(store, 2)


def test_generate_stops_if_saving_fails(page, store):
    page.route("**/api/rounds/2/config", lambda r: r.abort())
    page.goto("/#/round/2")
    remove_person(page, "Ann")
    page.get_by_role("button", name="Generate pairings").click()

    expect(page.locator("#toast.error")).to_be_visible()
    expect(page.locator(".dirty-hint")).to_be_visible()
    assert not (store.path / "solution_000002.toml").exists()


def test_try_for_longer_uses_unsaved_settings(page, store):
    page.goto("/#/round/1")
    remove_person(page, "Ann")
    page.get_by_role("button", name="Try for longer").click()

    expect(page.locator("#solution-area")).to_contain_text("Sitting out")
    expect(page.locator(".chips").first).to_contain_text("Ann")
    expect(page.locator(".dirty-hint")).to_be_hidden()
    assert "Ann" not in names_in(store, 1)


def test_regenerate_can_be_retried_if_solving_fails(page, store):
    page.route("**/api/rounds/solve", lambda r: r.abort())
    page.goto("/#/round/1")
    remove_person(page, "Ann")
    save = page.get_by_role("button", name="Save & regenerate")
    save.click()
    expect(page.locator("#toast.error")).to_be_visible()

    page.unroute("**/api/rounds/solve")
    save.click()
    expect(page.locator("#solution-area")).to_contain_text("Sitting out")
    assert "Ann" not in names_in(store, 1)


def test_settings_cannot_change_while_generating(page):
    held = hold(page, "**/api/rounds/solve")
    page.goto("/#/round/2")
    page.get_by_role("button", name="Generate pairings").click()
    solve = wait_for(page, held)
    assert page.locator("#config-area").evaluate("e => e.inert")
    release(page, solve)
    expect(page.locator(".pair").first).to_be_visible()
    assert not page.locator("#config-area").evaluate("e => e.inert")


# --------------------------------------------------------------------------- #
# leaving with unsaved changes asks first
# --------------------------------------------------------------------------- #
def go_by_tab(page):
    open_tab(page, "People")


def go_by_logo(page):
    page.locator(".logo-link").click()


def go_by_back(page):
    page.evaluate("history.back()")


@pytest.mark.parametrize("leave", [go_by_tab, go_by_logo, go_by_back])
def test_leaving_unsaved_settings_asks_first(page, dialogs, leave):
    page.goto("/#/rounds")
    page.get_by_role("link", name="Round 2").click()
    remove_person(page, "Ann")

    leave(page)
    page.wait_for_timeout(300)
    assert [kind for kind, _ in dialogs] == ["confirm"]
    assert page.url.endswith("#/round/2")
    expect_page(page, "Rounds", "Round 2")
    expect(page.locator(".chips").first).to_contain_text("Ann")

    dialogs.accept = True
    leave(page)
    expect(page.locator("#config-area")).to_have_count(0)
    assert len(dialogs) == 2

    # the change was dropped, so nothing more is asked
    page.goto("/#/round/2")
    expect(page.locator(".chips").first).to_have_text("Nobody removed.")
    open_tab(page, "History")
    expect_page(page, "History", "History")
    assert len(dialogs) == 2


def test_staying_keeps_back_button_working(page, dialogs):
    page.goto("/#/people")
    expect_page(page, "People", "People")
    page.evaluate("location.hash = '#/round/2'")
    remove_person(page, "Ann")
    open_tab(page, "History")
    page.wait_for_timeout(300)
    assert page.url.endswith("#/round/2")

    dialogs.accept = True
    go_by_back(page)
    expect_page(page, "People", "People")


def test_leaving_after_undoing_or_saving_does_not_ask(page, dialogs):
    page.goto("/#/round/2")
    remove_person(page, "Ann")
    page.locator("#undo-config").click()
    open_tab(page, "People")
    expect_page(page, "People", "People")

    page.goto("/#/round/2")
    remove_person(page, "Ann")
    page.locator("#save-config").click()
    expect(page.locator("#toast")).to_have_text("Configuration saved")
    open_tab(page, "People")
    expect_page(page, "People", "People")
    assert dialogs == []


def test_leaving_unsaved_template_asks_first(page, store, dialogs):
    page.goto("/#/email")
    subject = page.locator("#tpl-subject")
    subject.fill("Coffee!")
    open_tab(page, "People")
    page.wait_for_timeout(300)
    assert len(dialogs) == 1
    expect(subject).to_have_value("Coffee!")

    page.locator("#save-tpl").click()
    expect(page.locator("#toast")).to_have_text("Templates saved")
    open_tab(page, "People")
    expect_page(page, "People", "People")
    assert len(dialogs) == 1
    assert (store.path / "templates" / "subject.txt").read_text() == "Coffee!"


def test_looking_at_starter_template_does_not_ask(page, dialogs):
    page.goto("/#/email")
    expect(page.locator("#tpl-subject")).not_to_have_value("")
    open_tab(page, "People")
    expect_page(page, "People", "People")
    assert dialogs == []


def test_reloading_with_unsaved_settings_asks_first(page, dialogs):
    dialogs.accept = True
    page.goto("/#/round/2")
    page.reload()
    assert dialogs == []
    remove_person(page, "Ann")
    page.reload()
    assert [kind for kind, _ in dialogs] == ["beforeunload"]


# --------------------------------------------------------------------------- #
# slow replies don't disturb a page opened since
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "slow, url",
    [
        ("overview", "**/api/status"),
        ("rounds", "**/api/rounds"),
        ("round/2", "**/api/rounds/2"),
        ("email", "**/api/templates"),
        ("history", "**/api/history"),
    ],
)
@pytest.mark.parametrize("fails", [False, True])
def test_slow_page_does_not_replace_newer_one(page, slow, url, fails):
    page.goto("/#/people")
    expect_page(page, "People", "People")
    held = hold(page, url)
    page.evaluate("view => { location.hash = '#/' + view }", slow)
    route = wait_for(page, held)
    open_tab(page, "People")
    expect_page(page, "People", "People")
    if fails:
        route.abort()
        page.wait_for_timeout(300)
    else:
        release(page, route)
    expect_page(page, "People", "People")


def test_rounds_opened_quickly_show_the_last(page):
    held = hold(page, "**/api/rounds/1")
    page.goto("/#/round/1")
    route = wait_for(page, held)
    page.evaluate("location.hash = '#/round/2'")
    expect_page(page, "Rounds", "Round 2")
    release(page, route)
    expect_page(page, "Rounds", "Round 2")


@pytest.mark.parametrize(
    "start, button, url",
    [
        ("round/2", "Generate pairings", "**/api/rounds/solve"),
        ("round/1", "Try for longer", "**/api/rounds/solve"),
        ("round/1", "Push Ann and Bob apart", "**/api/rounds/solve"),
        ("overview", "Generate pairings", "**/api/rounds/solve"),
    ],
)
def test_finishing_does_not_pull_you_back(page, dialogs, start, button, url):
    held = hold(page, url)
    page.goto(f"/#/{start}")
    page.get_by_role("button", name=button).click()
    route = wait_for(page, held)
    open_tab(page, "People")
    expect_page(page, "People", "People")
    release(page, route)
    expect(page.locator("#toast.show")).to_be_visible()
    expect(page.locator("#toast.error")).to_have_count(0)
    expect_page(page, "People", "People")
    assert page.url.endswith("#/people")
    assert dialogs == []


def test_saving_does_not_pull_you_back(page, store, dialogs):
    held = hold(page, "**/api/rounds/solve")
    page.goto("/#/round/1")
    remove_person(page, "Ann")
    page.get_by_role("button", name="Save & regenerate").click()
    route = wait_for(page, held)
    open_tab(page, "People")  # already saved, so nothing to ask about
    expect_page(page, "People", "People")
    release(page, route)
    expect_page(page, "People", "People")
    assert dialogs == []
    assert "Ann" not in names_in(store, 1)


def test_adding_someone_does_not_pull_you_back(page, store):
    page.goto("/#/people")
    page.locator("#new-name").fill("Gus")
    held = hold(page, "**/api/people")
    page.locator("#add-person").click()
    route = wait_for(page, held)
    open_tab(page, "History")
    expect_page(page, "History", "History")
    release(page, route)
    expect_page(page, "History", "History")
    assert "Gus" in store.load_people()


# --------------------------------------------------------------------------- #
# values from files are shown as text
# --------------------------------------------------------------------------- #
def test_round_file_cannot_inject_markup(page, store):
    markup = "<img src=x onerror='window.injected = true'>"
    (store.path / "round_000002.toml").write_text(
        f"""number = 2
date = 2026-06-01
notes = "{markup}"
cost_of_not_pairing = "\\">{markup}"

[[remove]]
name = "Bob"
until = "{markup}"

[[override]]
pair = ["Ann", "{markup}"]
weight = "{markup}"
"""
    )
    page.goto("/#/round/2")
    expect(page.locator("#config-area")).to_contain_text("onerror")
    page.wait_for_timeout(300)
    assert page.locator("#main img").count() == 0
    assert page.evaluate("window.injected") is None


@pytest.mark.parametrize("view", ["overview", "rounds", "round/1", "email", "history"])
@pytest.mark.parametrize("field", ["round", "cost", "caviats", "number", "date"])
def test_other_values_cannot_inject_markup(page, store, view, field):
    markup = "<img src=x onerror='window.injected = true'>"
    solution = {"cost": 5, "round": 1, "caviats": [], field: markup}
    if field == "caviats":
        solution["caviats"] = [markup]
    # Ann and Bob twice, so that History lists them as a repeat
    for n in (1, 2):
        if field != "round":
            solution["round"] = n
        (store.path / f"solution_{n:06d}.toml").write_text(
            f"cost = {toml(solution['cost'])}\n"
            + f"round = {toml(solution['round'])}\n"
            + '[[pair]]\nprimary = "Ann"\nsecondary = "Bob"\n'
            + f"caviats = [{', '.join(toml(c) for c in solution['caviats'])}]\n"
        )
    if field in ("number", "date"):
        values = {"number": 1, "date": "2026-05-01", field: markup}
        (store.path / "round_000001.toml").write_text(
            f"number = {toml(values['number'])}\ndate = {toml(values['date'])}\n"
        )
    page.goto(f"/#/{view}")
    expect(page.locator("#main .card").first).to_be_visible()
    if view == "history" and page.locator("#person-select").count():
        page.locator("#person-select").select_option("Ann")
    page.wait_for_timeout(200)
    assert page.locator("#main img").count() == 0
    assert page.evaluate("window.injected") is None
