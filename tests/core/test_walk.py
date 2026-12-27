"""A newest-first listing is walked to a stored time, not to a known entry (ADR-0019)."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

from collector.storage import database, transaction, walk
from collector.storage.queue import queue_add, queue_wake

START = datetime(2026, 12, 1, tzinfo=timezone.utc)
SIZE = 4


def at(hour):
    return (START + timedelta(hours=hour)).isoformat()


def url(number):
    return f"https://example.invalid/list?page={number}"


class WalkTest(unittest.TestCase):
    """The listing has one entry an hour; an entry is its hour."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.database = Path(folder.name) / "x.sqlite"
        database.prepare(self.database, "")
        self.hours = list(range(12))
        self.seen = set()

    def read(self, number, **options):
        """Save page `number` as the collector does; returns the page to read next."""
        shown = sorted(self.hours, reverse=True)[(number - 1) * SIZE : number * SIZE]
        page = walk.Page(
            listing="list",
            first=number == 1,
            times=tuple(map(at, shown)),
            new=not self.seen.issuperset(shown),
            next_url=url(number + 1) if number * SIZE < len(self.hours) else None,
            **options,
        )
        self.seen.update(shown)
        with transaction(self.database) as db:
            queue_add(db, url(number), "list", 0)
            following = walk.step(db, page, url(number), 0)
            if following:
                queue_wake(db, following, "list", 0)
        return None if following is None else int(following.rsplit("=", 1)[1])

    def walk_from(self, number):
        while number is not None:
            number = self.read(number)

    def sql(self, sql, *values):
        with transaction(self.database) as db:
            return db.execute(sql, values).fetchone()

    def test_the_first_walk_reads_to_the_end_and_the_next_only_what_is_new(self):
        self.walk_from(1)
        self.assertEqual(set(range(12)), self.seen)
        self.assertEqual((at(11), None), self.sql("SELECT covered_at,next_url FROM walk"))
        self.hours += [12, 13]
        self.assertIsNone(self.read(1))

    def test_a_stop_while_catching_up_and_a_second_outage_leave_no_gap(self):
        self.walk_from(1)
        self.hours += range(12, 40)
        self.assertEqual(3, self.read(self.read(1)))  # stopped after two pages
        self.hours += range(40, 60)
        self.assertIsNone(self.read(1))  # known or not, the running walk keeps its boundary
        self.walk_from(3)
        self.walk_from(1)
        self.assertEqual(set(self.hours), self.seen)
        self.assertEqual((at(59),), self.sql("SELECT covered_at FROM walk"))

    def test_entries_another_listing_saved_do_not_end_the_walk(self):
        self.walk_from(1)
        self.hours += range(12, 40)
        self.seen.update(range(28, 40))
        self.walk_from(1)
        self.assertEqual(set(self.hours), self.seen)

    def test_a_walk_whose_page_was_given_up_begins_again_with_its_boundary(self):
        self.walk_from(1)
        self.hours += range(12, 40)
        self.assertEqual(2, self.read(1))
        self.sql("UPDATE queue SET status='failed' WHERE url=?", url(2))
        self.hours += range(40, 44)
        self.walk_from(1)
        self.assertEqual(set(self.hours), self.seen)

    def test_a_few_old_entries_on_a_page_do_not_end_a_walk(self):
        fresh = [at(hour) for hour in range(20, 30)]
        page = walk.Page("list", True, (*fresh, at(0), at(1)), True, url(2))
        self.assertFalse(walk.reached(page, walk.moment(at(10))))
        self.assertTrue(walk.reached(page, walk.moment(at(22))))

    def test_a_listing_read_before_walks_goes_back_before_its_last_read(self):
        with transaction(self.database) as db:
            queue_add(db, url(1), "list", 0)
            db.execute("UPDATE queue SET status='done', done_at=?", (at(0),))
        self.hours = list(range(-24 * 20, 48))
        self.walk_from(1)
        self.assertLessEqual(min(self.seen), -24 * 14)
        self.assertGreater(min(self.seen), -24 * 15)

    def test_a_listing_split_at_once_leaves_its_first_walk_to_the_finer_ones(self):
        self.assertIsNone(self.read(1, split=True))
        self.hours += range(12, 24)
        self.assertEqual(2, self.read(1, split=True))

    def test_a_listing_cut_before_the_boundary_says_so(self):
        self.walk_from(1)
        self.hours = list(range(20, 24))
        with self.assertLogs("fl_curiosity.collector", "WARNING") as logs:
            self.assertIsNone(self.read(1, cut=True))
        self.assertIn(at(11), logs.output[0])


if __name__ == "__main__":
    unittest.main()
