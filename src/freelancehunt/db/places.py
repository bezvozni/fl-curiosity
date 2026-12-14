"""Where Freelancehunt's downloaded files go in cloud storage (collector.offload, ADR-0018):

    <login>/works/<work-title>-<work_id>/NN-<name>-<sha8>.<ext>       portfolio work media
    projects/<project-title>-<project_id>/NN-<name>-<sha8>.<ext>      project attachments

NN is the file's position on its page. A file found in several places takes the first of
this list, from the latest version.
"""

from collector.offload import Place, entity

WORKS = """
SELECT m.url, v.freelancer_login, v.title, v.work_id, m.position
FROM work_media AS m
JOIN placing AS p ON p.url = m.url
JOIN work_version AS v ON v.version_id = m.version_id
ORDER BY v.observed_at DESC, m.position
"""

PROJECTS = """
SELECT a.url, v.title, v.project_id, a.position, a.name
FROM project_attachment AS a
JOIN placing AS p ON p.url = a.url
JOIN project_page_version AS v ON v.version_id = a.version_id
ORDER BY v.observed_at DESC, a.position
"""


def places(db):
    for url, login, title, work_id, position in db.execute(WORKS):
        yield Place(url, (login or "_unknown", "works", entity(title, work_id)), position)
    for url, title, project_id, position, name in db.execute(PROJECTS):
        yield Place(url, ("projects", entity(title, project_id)), position, name)
