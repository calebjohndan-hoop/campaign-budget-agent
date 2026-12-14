"""Read-only access to the supplied SQLite files, all attached to one connection per thread."""
import sqlite3
import threading

from config import DATASET

TABLES = (
    "ads", "case_scopes", "delivery_report", "outcome_reports", "secondary_reports",
    "ad_limits", "ab_tests", "video_segment_metrics",
)
_local = threading.local()


def connect():
    con = getattr(_local, "con", None)
    if con is None:
        con = sqlite3.connect("file::memory:", uri=True)
        for t in TABLES:
            path = DATASET / f"{t}.sqlite"
            if not path.exists():
                raise FileNotFoundError(f"missing dataset file: {path}")
            # mode=ro: input data must stay read-only.
            con.execute(f"ATTACH DATABASE ? AS {t}", (path.as_uri() + "?mode=ro",))
        con.row_factory = sqlite3.Row
        _local.con = con
    return con


def rows(sql, params=()):
    return [dict(r) for r in connect().execute(sql, params)]


def in_clause(values):
    """('?,?,?', tuple) for an IN (...) filter; never interpolate values into SQL."""
    values = tuple(values)
    return ",".join("?" * len(values)) or "NULL", values
