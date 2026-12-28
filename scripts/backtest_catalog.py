"""Backtest catalog watching against archived OpenRouter catalogs.

Rebuilds each model id's first-seen date from Wayback snapshots of
/api/v1/models (plus the catalog's own `created` field) and compares it with
release dates: stealth ids via eval/reveals.json, named ids via the
model-chronicle dataset. Snapshots are sparse, so first-seen is an upper
bound and short-lived ids can be missed entirely.

    python scripts/backtest_catalog.py --cache wayback-cache --out backtest.json
"""
import argparse
import gzip
import json
import os
import re
import stat
import statistics
import sys
import tempfile
import time
import unicodedata
import urllib.request
import zlib
from datetime import date, datetime, timezone

CATALOG = "openrouter.ai/api/v1/models"
CHRONICLE = "https://majiayu000.github.io/model-chronicle/dataset/models.json"


def get(url, timeout=60):
    request = urllib.request.Request(url, headers={"User-Agent": "stealthprint-backtest"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read()
    return gzip.decompress(body) if body[:2] == b"\x1f\x8b" else body


def catalog_rows(body):
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except (OSError, EOFError, zlib.error) as error:
            raise ValueError("invalid gzip snapshot") from error
    payload = json.loads(body)
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not all(
        isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"].strip()
        for row in rows
    ):
        raise ValueError("expected a catalog data array with model IDs")
    links = payload.get("links", {})
    total = payload.get("total_count", len(rows))
    if (not isinstance(links, dict) or links.get("next") or
            type(total) is not int or total != len(rows)):
        raise ValueError("archive snapshot is not a complete catalog")
    return rows


def snapshots(cache, since="2025"):
    os.makedirs(cache, exist_ok=True)
    cdx = json.loads(get("https://web.archive.org/cdx/search/cdx?url=%s&from=%s&output=json"
                         "&fl=timestamp&filter=statuscode:200&collapse=timestamp:8" % (CATALOG, since)))
    out = {}
    listed = [stamp for (stamp,) in cdx[1:]]
    for stamp in listed:
        path = os.path.join(cache, stamp + ".json")
        try:
            with open(path, "rb") as stream:
                cached = stream.read()
        except FileNotFoundError:
            pass
        else:
            try:
                out[stamp] = catalog_rows(cached)
                continue
            except ValueError as error:
                print("retry invalid cache %s: %s" % (stamp, error), file=sys.stderr)

        try:
            body = get("https://web.archive.org/web/%sid_/https://%s" % (stamp, CATALOG))
            time.sleep(0.2)
            rows = catalog_rows(body)
        except (OSError, EOFError, ValueError, zlib.error) as error:
            print("skip %s: %s" % (stamp, error), file=sys.stderr)
            continue
        # Publish only complete, usable snapshots; an interrupted write must
        # not leave a cache hit at the final path.
        with tempfile.TemporaryDirectory(dir=cache) as temporary:
            staged = os.path.join(temporary, "snapshot.json")
            with open(staged, "wb") as stream:
                stream.write(body)
            os.replace(staged, path)
        out[stamp] = rows
    return out, sorted(set(listed).difference(out))


def first_seen(snaps):
    seen = {}
    for stamp in sorted(snaps):
        day = date(int(stamp[:4]), int(stamp[4:6]), int(stamp[6:8]))
        for entry in snaps[stamp]:
            row = seen.setdefault(entry["id"], {"first": day, "first_archived": day, "last": day, "created": None})
            row["last"] = day
            value = entry.get("created")
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                try:
                    created = datetime.fromtimestamp(value, timezone.utc).date()
                except (OverflowError, OSError, ValueError):
                    # Bad optional metadata must not discard a dated archive observation.
                    continue
                row["created"] = created
                row["first"] = min(row["first"], created)
    return seen


def norm(text):
    # Ignore name punctuation, but keep each numeric component intact (2.10 != 21.0).
    text = unicodedata.normalize("NFC", text.lower())
    return tuple(token for token in re.findall(r"\d+|.", text)
                 if token.isalnum() or unicodedata.category(token[0]).startswith("M"))


def named_leads(seen, chronicle, start):
    index = {}
    for model_id, row in seen.items():
        # A preview can predate a separately announced final release. Keep its qualifier.
        slug = re.sub(r"-(instruct|chat|it)$", "", model_id.split("/", 1)[-1].split(":")[0])
        key = norm(slug)
        if key:
            index.setdefault(key, []).append((row["first"], model_id))
    rows = []
    for model in chronicle:
        announced = str((model.get("dates") or {}).get("announced") or "")
        if len(announced) < 10 or date.fromisoformat(announced[:10]) < start:
            continue
        hits = index.get(norm(model["id"])) or index.get(norm(model["name"]))
        if hits:
            first, catalog_id = min(hits)
            rows.append({"chronicle": model["id"], "catalog": catalog_id, "announced": announced[:10],
                         "first_seen": first.isoformat(),
                         "first_archived": seen[catalog_id]["first_archived"].isoformat(),
                         "lead_days": (date.fromisoformat(announced[:10]) - first).days})
    return rows


def write_report(path, text):
    # open(..., "w") follows output symlinks. Keep the link itself intact.
    target = os.path.realpath(path)
    try:
        info = os.stat(target)
    except FileNotFoundError:
        info = None
    if info is not None and (not stat.S_ISREG(info.st_mode) or info.st_nlink > 1):
        # A stream or shared inode cannot be replaced without changing its meaning.
        with open(target, "w", encoding="utf-8") as stream:
            stream.write(text)
        return
    if info is not None and not os.access(target, os.W_OK):
        raise PermissionError("report is not writable: " + target)

    with tempfile.TemporaryDirectory(dir=os.path.dirname(target)) as temporary:
        staged = os.path.join(temporary, "report.json")
        with open(staged, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        if info is not None:
            os.chmod(staged, stat.S_IMODE(info.st_mode))
        os.replace(staged, target)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--cache", default="wayback-cache")
    ap.add_argument("--since", default="2025")
    ap.add_argument("--reveals", default=os.path.join(os.path.dirname(__file__), "..", "eval", "reveals.json"))
    ap.add_argument("--chronicle", default=CHRONICLE, help="model-chronicle models.json URL or path")
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)

    snaps, unavailable = snapshots(args.cache, args.since)
    if not snaps:
        ap.error("no usable Wayback catalog snapshots in the requested window")
    seen = first_seen(snaps)
    start = date(int(min(snaps)[:4]), int(min(snaps)[4:6]), int(min(snaps)[6:8]))
    reveals = json.load(open(args.reveals, encoding="utf-8"))["reveals"]
    stealth = []
    for item in reveals:
        row = seen.get(item["stealth"])
        lead = None
        if row and item["release"] and item["status"] == "confirmed":
            lead = (date.fromisoformat(item["release"]) - row["first"]).days
        stealth.append(dict(item, first_seen=row["first"].isoformat() if row else None,
                            first_archived=row["first_archived"].isoformat() if row else None,
                            last_seen=row["last"].isoformat() if row else None, lead_days=lead))

    if args.chronicle.startswith("http"):
        chronicle = json.loads(get(args.chronicle))
    else:
        chronicle = json.load(open(args.chronicle, encoding="utf-8"))
    if isinstance(chronicle, dict):
        chronicle = chronicle.get("models")
    if not isinstance(chronicle, list):
        ap.error("expected a chronicle array or an object with a models array")
    named = named_leads(seen, chronicle, start)

    events = {}
    for row in stealth:
        if row["lead_days"] is not None:
            key = row["chronicle"] or row["revealed"]
            events[key] = max(events.get(key, -10**6), row["lead_days"])
    stealth_leads = sorted(events.values())
    report = {
        "snapshots": len(snaps), "window": [min(snaps), max(snaps)], "catalog_ids": len(seen),
        "archive_coverage": {"listed_snapshots": len(snaps) + len(unavailable),
                             "unavailable_timestamps": unavailable},
        "stealth": stealth,
        "stealth_summary": {"confirmed_release_events": len(stealth_leads),
                            "median_lead_days": statistics.median(stealth_leads) if stealth_leads else None,
                            "positive": sum(lead > 0 for lead in stealth_leads)},
        "named_summary": {"matched": len(named),
                          "median_lead_days": statistics.median([r["lead_days"] for r in named]) if named else None,
                          "lead_ge_2_days": sorted((r for r in named if r["lead_days"] >= 2),
                                                   key=lambda r: -r["lead_days"])},
        "named": named,
    }
    text = json.dumps(report, ensure_ascii=False, indent=1, default=str)
    if args.out:
        write_report(args.out, text)
    print(json.dumps({k: report[k] for k in ("snapshots", "window", "catalog_ids", "archive_coverage", "stealth_summary")}, indent=1))
    for row in stealth:
        print("%-34s first=%s release=%s lead=%s %s" % (row["stealth"], row["first_seen"], row["release"],
                                                       row["lead_days"], row["status"]))


if __name__ == "__main__":
    main()
