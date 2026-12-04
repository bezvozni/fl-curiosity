"""Each test must use its own new database; live databases are never opened."""

from pathlib import Path
import sys
import tempfile
import unittest
from urllib.parse import unquote


class DatabaseGuard:
    def __init__(self, allowed):
        self.allowed = [Path(path).resolve() for path in allowed]
        self.current = None
        self.owners = {}

    def check(self, database):
        if self.current is None:
            return
        value = str(database)
        if value in (":memory:", ""):
            return
        if value.startswith("file:"):
            value = unquote(value[5:].split("?")[0])
            if value.startswith(":memory:"):
                return
            # file:///D:/x and file:/D:/x both name the Windows path D:/x.
            if value.lstrip("/")[1:2] == ":":
                value = value.lstrip("/")
        path = Path(value).resolve()
        if not any(path.is_relative_to(root) for root in self.allowed):
            raise RuntimeError(f"test opened a database outside test folders: {path}")
        # The same test may reopen its database; another test may not inherit it.
        if self.owners.setdefault(path, self.current) != self.current:
            raise RuntimeError(f"test reused another test's database: {path}")

    def install(self):
        def hook(event, arguments):
            if event == "sqlite3.connect":
                self.check(arguments[0])

        sys.addaudithook(hook)


def runner(temporary, data_tmp, **options):
    guard = DatabaseGuard([temporary, data_tmp, tempfile.gettempdir()])
    guard.install()

    class Result(unittest.TextTestResult):
        started = 0

        def startTest(self, test):
            Result.started += 1
            guard.current = (Result.started, test.id())
            super().startTest(test)

        def stopTest(self, test):
            super().stopTest(test)
            guard.current = None

    return unittest.TextTestRunner(resultclass=Result, **options)
