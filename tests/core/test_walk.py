"""A newest-first listing is walked to a stored time, not to a known entry (ADR-0019, 0021, 0023)."""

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
        self.start = at(-1)

    def read(self, number, hours=None, **options):
        """Save page `number` as the collector does; returns the page to read next.
        hours: the entries of an older listing the site answers from."""
        shown = sorted(self.hours if hours is None else hours, reverse=True)[
            (number - 1) * SIZE : number * SIZE
        ]
        page = walk.Page(
            listing="list",
            first=number == 1,
            times=tuple(map(at, shown)),
            new=not self.seen.issuperset(shown),
            next_url=url(number + 1) if number * SIZE < len(self.hours) else None,
            start=self.start,
            **options,
        )
        self.seen.update(shown)
        with transaction(self.database) as db:
            queue_add(db, url(number), "list", 0)
            following = walk.step(db, page, url(number), 0)
            if following:
                queue_wake(db, following, "list", 0)
        return None if following is None else int(following.rsplit("=", 1)[1])

    def walk_from(self, number, **options):
        while number is not None:
            number = self.read(number, **options)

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

    def test_a_page_of_an_older_listing_is_read_again_and_does_not_end_the_walk(self):
        # 27.12: page 4 showed the listing of a day before, the walk took it for its boundary.
        self.walk_from(1)
        old = list(self.hours)
        self.hours += range(12, 60)
        self.assertEqual(2, self.read(1))
        self.assertEqual(2, self.read(2, old))
        self.assertEqual((at(11),), self.sql("SELECT covered_at FROM walk"))
        self.walk_from(2)
        self.assertEqual(set(self.hours), self.seen)
        self.assertEqual((at(59), 0), self.sql("SELECT covered_at,rereads FROM walk"))

    def test_page_1_of_an_older_listing_does_not_move_the_boundary_back(self):
        self.walk_from(1)
        self.assertIsNone(self.read(1, range(5)))
        self.assertEqual((at(11),), self.sql("SELECT covered_at FROM walk"))

    def test_a_hole_of_the_listing_itself_does_not_stop_the_walk(self):
        self.hours = [*range(12), *range(100, 104)]
        with self.assertLogs("fl_curiosity.collector", "WARNING"):
            self.walk_from(1)
        self.assertEqual(set(self.hours), self.seen)

    def test_a_part_of_the_listing_does_not_end_or_move_a_walk(self):
        # 27.12: page 1 named 6688 jobs instead of 72380 and showed 5 of the last hour's 60.
        self.hours = list(range(40))
        self.walk_from(1, total=1000)
        self.hours += range(40, 80)
        sparse = [0, 3, 9, 79]
        self.assertEqual(1, self.read(1, sparse, total=90))
        self.assertEqual((at(39),), self.sql("SELECT covered_at FROM walk"))
        self.assertEqual(2, self.read(1, total=1040))
        self.assertEqual(2, self.read(2, [*sparse, 76, 77, 78, 79], total=90))
        self.walk_from(2, total=1040)
        self.assertEqual(set(self.hours), self.seen)
        self.assertEqual((at(79), 1040), self.sql("SELECT covered_at,total FROM walk"))

    def test_the_whole_listing_after_a_part_is_walked_from_the_start(self):
        self.start = at(0)
        self.hours = list(range(40))
        self.read(1, [0, 39], total=90)
        self.assertEqual((at(39),), self.sql("SELECT covered_at FROM walk"))
        self.walk_from(1, total=1000)
        self.assertEqual(set(self.hours), self.seen)

    def test_a_walk_begun_on_a_part_begins_again_on_the_whole_listing(self):
        self.hours = list(range(40))
        self.assertEqual(2, self.read(1, [10, 20, 30, 35, 36, 39], total=90))
        self.assertIsNone(self.read(2, total=1000))
        self.walk_from(1, total=1000)
        self.assertEqual(set(self.hours), self.seen)

    def test_a_listing_that_has_shrunk_is_walked_after_all(self):
        self.walk_from(1, total=1000)
        self.hours += range(12, 20)
        with self.assertLogs("fl_curiosity.collector", "WARNING"):
            self.walk_from(1, total=90)
        self.assertEqual(set(self.hours), self.seen)

    def test_old_entries_are_not_the_end_of_a_page(self):
        times = (*(at(hour) for hour in range(20, 30)), at(0), at(1))
        page = walk.Page("list", True, times, True, url(2), at(0))
        self.assertEqual(walk.moment(at(20 - walk.JOIN_GAPS)), walk.joins_at(page))

    def test_boundaries_from_before_the_checks_are_dropped_once(self):
        self.walk_from(1)
        with transaction(self.database) as db:
            db.execute("ALTER TABLE walk DROP COLUMN total")
        database.prepare(self.database, "")
        self.assertEqual((None,), self.sql("SELECT covered_at FROM walk"))
        self.walk_from(1)
        database.prepare(self.database, "")
        self.assertEqual((at(11),), self.sql("SELECT covered_at FROM walk"))

    def test_a_few_old_entries_on_a_page_do_not_end_a_walk(self):
        fresh = [at(hour) for hour in range(20, 30)]
        page = walk.Page("list", True, (*fresh, at(0), at(1)), True, url(2), at(0))
        self.assertFalse(walk.reached(page, walk.moment(at(10))))
        self.assertTrue(walk.reached(page, walk.moment(at(22))))

    def test_the_first_walk_ends_at_the_start(self):
        self.start = at(100)
        self.hours = list(range(200))
        self.walk_from(1)
        self.assertLessEqual(min(self.seen), 100)
        self.assertGreater(min(self.seen), 100 - 2 * SIZE)

    def test_a_listing_cut_before_the_boundary_says_so(self):
        self.walk_from(1)
        self.hours = list(range(20, 24))
        with self.assertLogs("fl_curiosity.collector", "WARNING") as logs:
            self.assertIsNone(self.read(1, cut=True))
        self.assertIn(at(11), logs.output[0])


if __name__ == "__main__":
    unittest.main()
