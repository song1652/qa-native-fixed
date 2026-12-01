"""Smart Finder for main-frame Playwright actions on registered web origins."""
from functools import wraps
import json
import logging

from scripts.smart_finder_reporting import record_intervention
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout


RULES_FILE = Path(__file__).resolve().parents[1] / "config" / "smart_finder.json"
log = logging.getLogger(__name__)
ACTIONS = ("click", "fill", "clear", "check")

# Only a hit inside the popup, outside the target, counts as an obstruction.
_COVERS = """(nodes, selector) => {
    if (nodes.length !== 1) return false;
    const target = nodes[0], rect = target.getBoundingClientRect();
    if (!rect.width || !rect.height) return false;
    const x = (Math.max(0, rect.left) + Math.min(innerWidth, rect.right)) / 2;
    const y = (Math.max(0, rect.top) + Math.min(innerHeight, rect.bottom)) / 2;
    const hit = document.elementFromPoint(x, y);
    const blocker = hit && hit.closest(selector);
    return !!blocker && !blocker.contains(target) && !target.contains(hit);
}"""


class PopupBlockedError(RuntimeError):
    """A registered blocker prevented the original action."""


def _dismiss(locator, target, selector, rules, original_url):
    missing = target.count() == 0
    matches = []
    for rule in rules:
        targets = rule.get("blocked_targets")
        if missing:
            if not targets or selector is None:
                continue
        elif not target.evaluate_all(_COVERS, rule["popup"]):
            continue
        root = locator(f"css=:is({rule['popup']}):visible")
        count = root.count()
        if count > 1:
            raise PopupBlockedError("등록된 팝업이 여러 개 표시됐습니다")
        if count:
            matches.append((rule, root))
    if not matches:
        return None
    if len(matches) != 1:
        raise PopupBlockedError("등록된 방해 팝업을 하나로 특정할 수 없습니다")
    rule, root = matches[0]
    name = rule["name"]
    button = root.locator(f"css=:is({rule['close']}):visible")
    if button.count() != 1 or not button.is_enabled():
        raise PopupBlockedError(f"{name}: 닫기 버튼을 하나로 특정할 수 없습니다")
    if target.page.url != original_url:
        raise PopupBlockedError(f"{name}: 팝업 확인 중 페이지가 변경됐습니다")
    record_intervention()
    log.warning("스마트파인더 팝업 닫기: %s, 대상=%s", name, target)
    try:
        button.click(timeout=3000)
        # Re-query so a replacement popup also counts as still present.
        root.wait_for(state="hidden", timeout=3000)
    except PlaywrightError as exc:
        raise PopupBlockedError(f"{name}: 팝업 해제를 확인할 수 없습니다") from exc
    return name


def install_smart_finder(page):
    """Attach action handling to this test page only; observations keep their native API."""
    rules = json.loads(RULES_FILE.read_text(encoding="utf-8"))["popup_rules"]
    if not rules:
        return

    locator = page.locator

    def perform(original, target, selector, args, kwargs):
        original_url = page.url
        url = urlsplit(original_url)
        origin = f"{url.scheme}://{url.netloc}"
        applicable = []
        for rule in rules:
            if rule["origin"] != origin:
                continue
            targets = rule.get("blocked_targets")
            if targets is None or selector in targets:
                applicable.append(rule)
            elif selector is None and target.evaluate_all(
                "(els, css) => els.length === 1 && css.some(s => els[0].matches(s))", targets
            ):
                applicable.append(rule)
        if not applicable or kwargs.get("trial") or kwargs.get("force") or kwargs.get("position"):
            return original(*args, **kwargs)

        # A trial can wait/scroll but never sends the original click or input.
        name = _dismiss(locator, target, selector, applicable, original_url)
        if not name and target.count() <= 1:
            try:
                target.click(trial=True, timeout=kwargs.get("timeout"))
            except PlaywrightTimeout:
                if page.url == original_url:
                    name = _dismiss(locator, target, selector, applicable, original_url)
                if not name and original.__name__ == "click":
                    raise
        if name:
            if page.url != original_url:
                raise PopupBlockedError(f"{name}: 팝업 해제 중 페이지가 변경됐습니다")
            try:
                target.click(trial=True, timeout=kwargs.get("timeout"))
            except PlaywrightError as exc:
                raise PopupBlockedError(f"{name}: 원래 대상에 접근할 수 없습니다") from exc
        try:
            result = original(*args, **kwargs)
        except PlaywrightError as exc:
            if name:
                raise PopupBlockedError(f"{name}: 원래 동작 실패, 대상={target}") from exc
            raise
        if name:
            log.warning("스마트파인더 원래 동작 완료: %s, 대상=%s", name, target)
        return result

    def locator_action(original, target, selector):
        @wraps(original)
        def wrapped(*args, **kwargs):
            return perform(original, target, selector, args, kwargs)
        return wrapped

    def locator_factory(factory, *, css=False):
        @wraps(factory)
        def wrapped(*args, **kwargs):
            target = factory(*args, **kwargs)
            # Trial actions need a locator with the unwrapped Playwright methods.
            probe = factory(*args, **kwargs)
            selector = (args[0] if args else kwargs["selector"]) if css else None
            for action in ACTIONS:
                setattr(target, action, locator_action(getattr(target, action), probe, selector))
            return target
        return wrapped

    def page_action(original):
        @wraps(original)
        def wrapped(selector, *args, **kwargs):
            return perform(original, locator(selector), selector, (selector, *args), kwargs)
        return wrapped

    page.locator = locator_factory(locator, css=True)
    for method in ("get_by_role", "get_by_label", "get_by_text", "get_by_test_id",
                   "get_by_placeholder", "get_by_alt_text", "get_by_title"):
        setattr(page, method, locator_factory(getattr(page, method)))
    for action in ACTIONS:
        if hasattr(page, action):
            setattr(page, action, page_action(getattr(page, action)))
