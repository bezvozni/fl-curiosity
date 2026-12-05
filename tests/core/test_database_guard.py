"""The per-test database rule detects live and shared databases."""

from pathlib import Path
import tempfile
import unittest

from fl_curiosity.tests.database_guard import DatabaseGuard


class DatabaseGuardTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.guard = DatabaseGuard([self.root / "tests"])

    def test_one_test_may_reopen_its_database(self):
        self.guard.current = 1
        for _ in range(2):
            self.guard.check(self.root / "tests" / "a.sqlite")
        self.guard.check(":memory:")

    def test_another_test_may_not_reuse_it(self):
        path = self.root / "tests" / "a.sqlite"
        self.guard.current = 1
        self.guard.check(path)
        self.guard.current = 2
        with self.assertRaisesRegex(RuntimeError, "reused"):
            self.guard.check(path.as_uri() + "?mode=ro")

    def test_live_database_is_refused(self):
        self.guard.current = 1
        with self.assertRaisesRegex(RuntimeError, "outside"):
            self.guard.check(self.root / "data" / "freelancehunt.sqlite")


if __name__ == "__main__":
    unittest.main()
