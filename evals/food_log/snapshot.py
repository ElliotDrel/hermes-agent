"""Bound the time spent holding a read lock on a running gateway."""

import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

RESULTS = Path(__file__).parent / "results"


def readonly(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    db.row_factory = sqlite3.Row
    return db


@contextmanager
def snapshot(source: Path):
    with TemporaryDirectory() as scratch:
        path = Path(scratch) / "snapshot.db"
        with closing(readonly(source)) as live, closing(sqlite3.connect(path)) as target:
            deadline = monotonic() + 300

            def progress(status, remaining, total):
                if monotonic() >= deadline:
                    raise TimeoutError("Database snapshot timed out")

            # Pin a single WAL snapshot across steps, even as new commits arrive.
            live.execute("BEGIN")
            live.backup(target, pages=2048, progress=progress, sleep=0.05)
        with closing(readonly(path)) as db:
            yield db
