"""Collect public metadata into the persistent .monitor-data checkout."""

from contextlib import closing
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from stealthprint.updates import refresh_monitor


def refresh_once(directory):
    # Close releases SQLite's OS lock even on failure. Keep the lock file
    # outside the data checkout so it never becomes a published observation.
    directory = directory.resolve()
    lock_path = directory.with_name(directory.name + ".lock")
    with closing(sqlite3.connect(str(lock_path), timeout=0)) as lock:
        try:
            lock.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as error:
            raise SystemExit(f"Cannot lock {directory}: {error}") from error
        return refresh_monitor(directory)


if __name__ == "__main__":
    state = refresh_once(ROOT / ".monitor-data")
    for identity, source in state["sources"].items():
        print("%s: %s; last success: %s; baseline: %d records" % (
            identity, source["error"] or "ok", source.get("last_success_at", "never"),
            len(source.get("inventory", {}))))
    print("Retained %d change events; checked at %s" % (len(state["events"]), state["checked_at"]))
