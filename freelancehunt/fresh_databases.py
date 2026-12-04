"""Create empty Freelancehunt databases for one deployment test; never open existing ones."""

from ..paths import FREELANCEHUNT_DATA
from .watch_store import WatchStore


def create(root=FREELANCEHUNT_DATA):
    folder, database = root / "watch", root / "freelancehunt.sqlite"
    if root.exists():
        raise FileExistsError(f"test data already exists: {root}")
    store = WatchStore(folder, database)
    store.close()
    return folder / "queue.sqlite", database


if __name__ == "__main__":
    for path in create():
        print(path)
