"""Request a freelancer profile with its review pages and portfolio list."""

import json
import time
from urllib.parse import urlsplit

from ..parsing.freelancer import review_page
from ..parsing.reviews import valid_reviews


def fetch_freelancer(url, *, fetch):
    def relevant(request):
        target = urlsplit(request.url)
        return target.hostname == "freelancehunt.com" and not target.path.startswith("/cdn-cgi/")

    return fetch(
        url, ready=".profile-details .name", select_request=relevant, prepare=prepare_freelancer
    )


def prepare_freelancer(page, responses, issues, settle, deadline):
    tab = page.locator("#tab-reviews")
    if tab.count() and tab.first.is_visible():
        try:
            tab.first.click(timeout=max(1, min(5000, int((deadline - time.monotonic()) * 1000))))
            settle()
        except Exception as error:
            issues.append({"reviews_tab": type(error).__name__})
    portfolio = page.locator("#tab-portfolio")
    if portfolio.count() and portfolio.first.is_visible() and time.monotonic() < deadline:
        try:
            portfolio.first.click(timeout=5000)
            settle()
            more = page.locator("[data-portfolio-show-remaining]")
            if more.count() and more.first.is_visible() and time.monotonic() < deadline:
                more.first.click(timeout=5000)
                settle()
        except Exception as error:
            issues.append({"portfolio_action": type(error).__name__})
    if tab.count() and tab.first.is_visible() and time.monotonic() < deadline:
        tab.first.click(timeout=5000)
        settle()
    component = page.locator('[data-vue-component="ReviewsApp"][data-props]').first
    try:
        props = json.loads(component.get_attribute("data-props")) if component.count() else {}
        profile_id = props.get("profileId")
        if (
            props.get("profileType") != "developer"
            or type(profile_id) is not int
            or profile_id <= 0
        ):
            issues.append("missing_freelancer_review_config")
            return
    except (ValueError, TypeError):
        issues.append("invalid_freelancer_review_config")
        return
    number, count = 1, 1  # Пагинация: предел берём из ответа первой страницы.
    while number <= count:
        if time.monotonic() >= deadline:
            issues.append("review_pagination_timeout")
            break
        found = [
            r
            for r in responses
            if review_page(r.get("url", ""), profile_id) == number and r.get("status") == 200
        ]
        if not found:
            control = component.get_by_role("button", name=str(number), exact=True)
            if not control.count():
                control = component.get_by_role("link", name=str(number), exact=True)
            try:
                if not control.count() or not control.first.is_visible():
                    issues.append({"review_page_not_loaded": number})
                    break
                control.first.click(
                    timeout=max(1, min(5000, int((deadline - time.monotonic()) * 1000)))
                )
                settle()
                found = [
                    r
                    for r in responses
                    if review_page(r.get("url", ""), profile_id) == number
                    and r.get("status") == 200
                ]
                if not found:
                    issues.append({"review_page_not_loaded": number})
                    break
            except Exception as error:
                issues.append({"review_page": number, "error": type(error).__name__})
                break
        try:
            value = json.loads(found[-1]["body"])
            if found[-1]["status"] != 200 or not valid_reviews(value):
                raise ValueError("Invalid review response")
            if number == 1:
                count = max(1, value["pageCount"])
            elif value["pageCount"] != count:
                issues.append("reviews_changed_during_collection")
                break
        except (ValueError, TypeError, KeyError):
            issues.append({"invalid_review_page": number})
            break
        number += 1
