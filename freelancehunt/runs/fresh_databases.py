"""Create empty Freelancehunt databases for one deployment test; never open existing ones."""

from ...paths import FREELANCEHUNT_DATA, FREELANCEHUNT_V2_DB
from ..internals.jobs import WatchStore


def create(root=FREELANCEHUNT_DATA, database=FREELANCEHUNT_V2_DB):
    folder = root / "watch"
    for path in (root, database):
        if path.exists():
            raise FileExistsError(f"test data already exists: {path}")
    store = WatchStore(folder, database)
    store.close()
    return folder / "queue.sqlite", database


if __name__ == "__main__":
    for path in create():
        print(path)
