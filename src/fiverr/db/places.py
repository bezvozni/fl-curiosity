"""Where Fiverr's downloaded files go in cloud storage (collector.offload, ADR-0018):

    <seller>/gigs/<gig-slug>-<gig_id>/NN-<name>-<sha8>.<ext>         gig gallery, delivered work
    <seller>/portfolio/<project-title>-<project_id>/NN-<name>-<sha8>.<ext>
    <seller>/profile/NN-<name>-<sha8>.<ext>                            avatar, intro video

NN is the file's position on its page. A file found in several places takes the first of
this list, from the latest version.
"""

from urllib.parse import urlsplit

from collector.offload import Place, entity

GIGS = """
SELECT m.url, v.seller_username, v.url, v.gig_id, m.scope, m.position
FROM gig_media AS m
JOIN placing AS p ON p.url = m.url
JOIN gig_version AS v ON v.version_id = m.version_id
ORDER BY v.observed_at DESC, m.position
"""

PORTFOLIO = """
SELECT p.url, v.seller_username, v.title, v.project_id, i.position
FROM portfolio_item AS i
JOIN placing AS p ON p.url IN (i.media_url, i.preview_url)
JOIN portfolio_project_version AS v ON v.version_id = i.version_id
ORDER BY v.observed_at DESC, i.position
"""

PROFILE = """
SELECT p.url, v.username, CASE p.url WHEN v.profile_image_url THEN 1 ELSE 2 END
FROM seller_version AS v
JOIN placing AS p ON p.url IN (v.profile_image_url, v.intro_video_url)
ORDER BY v.observed_at DESC
"""


def gig_slug(url):
    """'logo-design' of https://www.fiverr.com/<seller>/logo-design?..."""
    parts = [part for part in urlsplit(url or "").path.split("/") if part]
    return parts[1] if len(parts) > 1 else ""


def places(db):
    for url, seller, gig_url, gig_id, scope, position in db.execute(GIGS):
        seller = seller or "_unknown"
        if scope == "seller_intro_video":
            yield Place(url, (seller, "profile"), position)
        else:
            yield Place(url, (seller, "gigs", entity(gig_slug(gig_url), gig_id)), position)
    for url, seller, title, project_id, position in db.execute(PORTFOLIO):
        folder = entity(title, project_id)
        yield Place(url, (seller or "_unknown", "portfolio", folder), position)
    for url, seller, position in db.execute(PROFILE):
        yield Place(url, (seller, "profile"), position)
