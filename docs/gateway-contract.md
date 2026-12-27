# The request gateway contract

The collectors reach the network only through a separate request gateway service
([ADR-0010](adr/0010-site-adapters.md)). It owns sessions, routes, protection, CAPTCHA and pacing;
this repository does not change it. Only [`gateway.py`](../src/collector/gateway.py) calls it,
and only a site adapter `<site>/fetch.py` asks `gateway.py` for pages.

## API used

- `POST /v1/fetch {"url", "key", "headers"}` — one GET of a site URL. `key` groups requests
  that share a session; `headers` is a short allow-list (`Range`, `Accept`, `Accept-Language`,
  `X-Requested-With`, `Referer`). The answer is
  `{status, url, headers, text | content_base64, route, replaced, outcome}`.
- `GET /v1/health` — readiness.
- Hosts are limited to each site's domains (Fiverr includes its media CDN); bodies up to 50 MB,
  so files are downloaded in 8 MB `Range` requests.

## Outcomes

| `outcome` | HTTP | Meaning for a collector |
|---|---|---|
| `page` | 200 | the site's answer, with the site's own status (206, 403, 404, 5xx are pages too); `replaced: true` means the key's session changed |
| `unavailable` | 503, or no answer | `GatewayBusy`: nothing reached the site. The worker that asked waits the gateway's `retry_after`; the whole process does when the gateway does not answer or says `shutting_down`, `gateway_unavailable` or `rate_limited` ([ADR-0020](adr/0020-one-refused-request-pauses-one-worker.md)) (without one: 30 s, 60 s, 120 s … at most 5 min, back to 30 s after a page), no attempt is spent and the page returns to the queue within a minute. Each answer is one line in `data/gateway-unavailable.jsonl` (time, error, retry_after, site, the gateway's `http_status` and answer; no URL or body) |
| `failed` | 400 | `GatewayRejected`: our request is wrong; a retry does not help |
| `failed` | 502 | `HTTPFailure("Gateway: <code>")`: the page is retried by the one retry rule ([ADR-0008](adr/0008-one-retry-rule.md)) |

Without `outcome` (an older gateway) a 503 is unavailable and anything else failed. The collectors
have no protection checks of their own: a CAPTCHA or block page that arrives as `page` is a gateway
fault to report with the URL, time, key and answer.

Never sent by a collector: `Cookie`, `User-Agent`, `Sec-CH-UA*`, `Accept-Encoding`, `Host`,
`Proxy-*`, connection headers, `Content-Length`, `Expect`.

## What sites need

- **Fiverr**: pages and the seller reviews/portfolio APIs; media from the CDN in `Range` chunks.
- **Upwork**: two public HTML pages — the job search (`/nx/search/jobs/?sort=recency&page=N`, also
  with category filters) and a job page (`/jobs/~<id>`); data comes from the HTML, its
  `__NUXT_DATA__` and JSON-LD. A private job answers HTTP 403 with "This job is a private listing."
  and must reach the collector as a page.
- **Freelancehunt**: the `api.freelancehunt.com/v2/projects` feed, HTML pages, and the reviews
  endpoint `/profile/dofetchreviews/...`, which answers JSON only with
  `X-Requested-With: XMLHttpRequest` and `Accept: application/json`.

YouTube videos of Freelancehunt portfolios are not downloaded; their links are kept in `work_media`.
