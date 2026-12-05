"""Request a portfolio work page with its media."""

import time
from urllib.parse import urlsplit


def fetch_showcase(url, *, fetch):
    return fetch(
        url,
        ready='main article[itemtype*="CreativeWork"]',
        prepare=prepare_portfolio,
        select_request=lambda r: urlsplit(r.url).hostname == "freelancehunt.com"
        and "/cdn-cgi/" not in r.url,
    )


CONTENT = 'main article[itemtype*="CreativeWork"] > .widgets'


def prepare_portfolio(page, responses, issues, settle, deadline):
    content = page.locator(CONTENT).first
    media = content.locator("iframe, video, audio, object, embed, img, a.photoswipe")
    actions = []
    for index in range(min(media.count(), 40)):
        if time.monotonic() >= deadline - 2:
            issues.append("portfolio_reveal_timeout")
            break
        node = media.nth(index)
        if node.is_visible():
            node.evaluate("""async n => {
                n.scrollIntoView({behavior:'smooth', block:'center'});
                const end=performance.now()+1200;
                do {
                    await new Promise(resolve=>setTimeout(resolve,50));
                    const r=n.getBoundingClientRect();
                    if(r.top<innerHeight && r.bottom>0) return;
                } while(performance.now()<end);
            }""")  # Ленивая загрузка: показываем элемент, не меняем его src.
            actions.append({"action": "reveal", "index": index})
    if media.count() > 40:
        issues.append("portfolio_reveal_limit")
    settle()
    inspection = content.evaluate("""(node) => ({
        elements: [...node.querySelectorAll('iframe,video,audio,object,embed,img,a.photoswipe')].map(n => ({
            tag:n.tagName.toLowerCase(), url:n.currentSrc || n.src || n.data || n.href || null,
            lazy_url:n.getAttribute('data-src'), type:n.getAttribute('type'), title:n.title || n.alt || null
        })),
        controls: [...node.querySelectorAll('button,[role=button]')].map(n => ({
            tag:n.tagName.toLowerCase(), text:n.innerText, action:n.getAttribute('data-action'),
            label:n.getAttribute('aria-label')
        }))
    })""") | {"actions": actions}
    if inspection["controls"]:
        issues.append({"portfolio_controls_need_handler": inspection["controls"]})
    return inspection
