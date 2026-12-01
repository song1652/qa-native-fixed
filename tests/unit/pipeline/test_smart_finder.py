"""Exercise Smart Finder through the same Playwright Page API as generated tests."""
import json

import pytest
from playwright.sync_api import expect, sync_playwright

from scripts import smart_finder
from scripts.error_policy import classify_error


ORIGIN = "https://qa.example.test"
RULE = {"origin": ORIGIN, "popup": "#tip", "close": ".dismiss", "name": "guide"}
HTML = """
<button id="target" onclick="this.textContent=Number(this.textContent)+1">0</button>
<input id="field">
<div id="tip" style="position:fixed;inset:0;background:white">
<button class="dismiss" onclick="this.parentElement.remove()">close</button></div>
"""


@pytest.fixture(scope="module")
def browser_instance():
    # Release Playwright's sync event loop before neighboring asyncio.run() tests.
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        yield browser
        browser.close()


@pytest.fixture
def web(browser_instance, tmp_path, monkeypatch):
    page = browser_instance.new_page()
    page.set_default_timeout(650)
    page.route(ORIGIN + "/**", lambda route: route.fulfill(body=HTML, content_type="text/html"))
    page.goto(ORIGIN)
    config = tmp_path / "smart_finder.json"
    monkeypatch.setattr(smart_finder, "RULES_FILE", config)

    def configure(*rules):
        config.write_text(json.dumps({"popup_rules": rules}))
        smart_finder.install_smart_finder(page)
        return page

    yield configure
    page.close()


@pytest.mark.parametrize("api", ["page", "locator"])
def test_one_dismiss_then_original_click_once(web, api, caplog):
    page = web(RULE)
    if api == "page":
        page.click("#target")
    else:
        page.locator("#target").click()
    expect(page.locator("#target")).to_have_text("1")
    expect(page.locator("#tip")).to_have_count(0)
    page.locator("#target").click()
    expect(page.locator("#target")).to_have_text("2")
    assert caplog.text.count("팝업 닫기: guide") == 1


def test_registered_missing_target_can_reappear(web):
    page = web(dict(RULE, blocked_targets=["#field"]))
    page.evaluate("""() => {document.querySelector('#field').remove();
        document.querySelector('.dismiss').onclick = () => {
            document.querySelector('#tip').remove();
            document.body.insertAdjacentHTML('beforeend','<input id="field">');
        }}""")
    page.locator("#field").fill("resume")
    expect(page.locator("#field")).to_have_value("resume")


def test_assertion_preserves_popup_and_failure(web):
    page = web(RULE)
    with pytest.raises(AssertionError):
        expect(page.locator("#tip")).to_be_hidden(timeout=100)
    expect(page.locator("#tip")).to_be_visible()


@pytest.mark.parametrize("rule", [dict(RULE, origin=ORIGIN + ".other"), dict(RULE, blocked_targets=["#other"])])
def test_unregistered_blocker_preserves_failure(web, rule):
    from playwright.sync_api import TimeoutError
    page = web(rule)
    with pytest.raises(TimeoutError):
        page.click("#target")
    expect(page.locator("#target")).to_have_text("0")
    expect(page.locator("#tip")).to_be_visible()


@pytest.mark.parametrize("mutation", [
    "document.querySelector('#tip').append(document.querySelector('.dismiss').cloneNode(true))",
    "document.querySelector('.dismiss').disabled=true",
    "document.querySelector('.dismiss').onclick=()=>{}",
    """document.querySelector('.dismiss').onclick=()=>{
        document.querySelector('#tip').remove();
        document.body.append(document.querySelector('#target').cloneNode(true))}""",
    "document.querySelector('.dismiss').onclick=()=>{document.querySelector('#tip').remove(); document.querySelector('#target').remove()}",
])
def test_ambiguous_or_failed_recovery_blocks_healing(web, mutation):
    page = web(RULE)
    page.evaluate("() => {" + mutation + "}")
    with pytest.raises(smart_finder.PopupBlockedError) as err:
        page.locator("#target").click()
    assert not classify_error(err.value)["can_heal"]


def test_unrelated_visible_popup_is_left_open(web):
    page = web(RULE)
    page.locator("#tip").evaluate("tip => tip.style.inset='100px auto auto 100px'")
    page.click("#target")
    expect(page.locator("#tip")).to_be_visible()
    expect(page.locator("#target")).to_have_text("1")


def test_generated_page_fixture_installs_rules(request, monkeypatch, tmp_path):
    config = tmp_path / "smart_finder.json"
    config.write_text(json.dumps({"popup_rules": [RULE]}))
    monkeypatch.setattr(smart_finder, "RULES_FILE", config)
    page = request.getfixturevalue("page")
    page.route(ORIGIN + "/**", lambda route: route.fulfill(body=HTML, content_type="text/html"))
    page.goto(ORIGIN)
    page.fill("#field", "ready")
    expect(page.locator("#field")).to_have_value("ready")
    expect(page.locator("#tip")).to_have_count(0)


def test_popup_appearing_while_original_target_loads(web):
    page = web(dict(RULE, blocked_targets=["#target"]))
    page.evaluate("""() => {
        const tip = document.querySelector('#tip'), target = document.querySelector('#target');
        tip.remove(); target.remove();
        tip.querySelector('.dismiss').onclick = () => {tip.remove(); document.body.append(target)};
        setTimeout(() => document.body.append(tip), 120);
    }""")
    page.click("#target")
    expect(page.locator("#target")).to_have_text("1")


def test_original_action_errors_after_dismissal_are_not_replayed(web):
    page = web(RULE)
    page.locator("#field").evaluate("field => field.readOnly = true")
    with pytest.raises(smart_finder.PopupBlockedError, match="원래 동작 실패"):
        page.fill("#field", "must not repeat")
    expect(page.locator("#field")).to_have_value("")
    expect(page.locator("#tip")).to_have_count(0)


def test_role_locator_recovers_only_for_the_registered_target(web):
    page = web(dict(RULE, blocked_targets=["#target"]))
    page.get_by_role("button", name="0").click()
    expect(page.locator("#target")).to_have_text("1")
