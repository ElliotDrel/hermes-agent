"""Bound the time spent holding a read lock on a running gateway."""

import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

RESULTS = Path(__file__).parent / "results"


def readonly(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    db.row_factory = sqlite3.Row
    return db


@contextmanager
def snapshot(source: Path):
    RESULTS.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=RESULTS) as scratch:
        path = Path(scratch) / "snapshot.db"
        with closing(readonly(source)) as live, closing(sqlite3.connect(path)) as target:
            live.backup(target, pages=256, sleep=0.05)
        with closing(readonly(path)) as db:
            yield db
