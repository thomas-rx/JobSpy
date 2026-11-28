"""Local producer and Muse inbox. Secrets come from the invoking environment."""

import argparse
import fcntl
import json
import os
import sqlite3
import sys
import time
import uuid
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def connect(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS seen(key TEXT PRIMARY KEY, fingerprint TEXT);
        CREATE TABLE IF NOT EXISTS baseline(source TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS offers_log(id TEXT PRIMARY KEY, key TEXT, detected INTEGER, seq INTEGER, published INTEGER, error TEXT);
        CREATE TABLE IF NOT EXISTS source_health(source TEXT PRIMARY KEY, succeeded INTEGER);
        CREATE TABLE IF NOT EXISTS snapshots(name TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS files(name TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS outbox(id INTEGER PRIMARY KEY, payload TEXT);
        CREATE TABLE IF NOT EXISTS inbox(seq INTEGER PRIMARY KEY, payload TEXT, status TEXT DEFAULT 'ready', proof TEXT);
        CREATE TABLE IF NOT EXISTS checkpoint(id INTEGER PRIMARY KEY CHECK(id=1), seq INTEGER);
        CREATE TABLE IF NOT EXISTS run_lease(id INTEGER PRIMARY KEY CHECK(id=1), owner TEXT, until INTEGER);
        INSERT OR IGNORE INTO checkpoint VALUES(1,0);
    """)
    return db


def request(path, payload=None):
    root = os.environ["FEED_URL"].rstrip("/")
    if not root.startswith("https://") and not root.startswith("http://127.0.0.1:"):
        raise ValueError("HTTPS required")
    token = os.environ["READ_TOKEN" if payload is None else "WRITE_TOKEN"]
    req = Request(
        root + path,
        data=payload.encode() if payload is not None else None,
        headers={
            "User-Agent": "JobSpy-Career-Feed/1.0",
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
        },
    )
    with urlopen(req, timeout=20) as response:
        return json.load(response)


def observe(db, row, seeded):
    key, fp = row["key"], row["fingerprint"]
    old = db.execute("SELECT fingerprint FROM seen WHERE key=?", (key,)).fetchone()
    if old and old[0] == fp:
        return
    if seeded:
        event = dict(
            event_id=str(uuid.uuid4()),
            change="updated" if old else "new",
            key=key,
            fingerprint=fp,
            site=row["site"],
            title=row["title"],
            url=row.get("official_url") or row["job_url"],
        )
        db.execute(
            "INSERT INTO offers_log(id,key,detected) VALUES(?,?,?)",
            (event["event_id"], key, int(time.time())),
        )
        db.execute("INSERT INTO outbox(payload) VALUES(?)", (json.dumps(event),))
    db.execute("INSERT OR REPLACE INTO seen VALUES(?,?)", (key, fp))


def ingest(db, args):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "examples"))
    import career_watch as career

    if args.mode == "mail":
        files = [
            p
            for p in sorted(args.source.glob("*.eml"))
            if not db.execute("SELECT 1 FROM files WHERE name=?", (p.name,)).fetchone()
        ]
        rows, _ = career.linkedin_alerts(args.source, files)
        state, _ = career.update_state({}, rows, "")
        groups = {"linkedin": list(state.values())}
        healthy = {"linkedin"}
    else:
        # Resolve latest once: the producer atomically replaces this symlink.
        snap = args.source.resolve(strict=True)
        if db.execute("SELECT 1 FROM snapshots WHERE name=?", (snap.name,)).fetchone():
            return
        report = json.loads((snap / "report.json").read_text())
        groups = {}
        for row in json.loads((snap / "offers.json").read_text()):
            if row["site"] != "linkedin":
                groups.setdefault(row["site"], []).append(row)
        healthy = set()
        failed = set()
        for q in report["queries"]:
            for site in q["sites"]:
                if site == "linkedin":
                    continue
                if (
                    q.get("skipped")
                    or q.get("errors", {}).get(site)
                    or q.get("warnings", {}).get(site)
                ):
                    failed.add(site)
                else:
                    healthy.add(site)
        healthy -= failed
    with db:
        for site in healthy | groups.keys():
            seeded = db.execute(
                "SELECT 1 FROM baseline WHERE source=?", (site,)
            ).fetchone()
            for row in groups.get(site, []):
                observe(db, row, seeded)
            if site in healthy:
                db.execute(
                    "INSERT OR REPLACE INTO source_health VALUES(?,?)",
                    (site, int(time.time())),
                )
                db.execute("INSERT OR IGNORE INTO baseline VALUES(?)", (site,))
        if args.mode == "snapshot":
            db.execute("INSERT INTO snapshots VALUES(?)", (snap.name,))
        if args.mode == "mail":
            db.executemany("INSERT INTO files VALUES(?)", [(p.name,) for p in files])


def publish(db):
    for item in db.execute("SELECT id,payload FROM outbox ORDER BY id").fetchall():
        event_id = json.loads(item["payload"])["event_id"]
        try:
            ack = request("/offers/events", item["payload"])
        except HTTPError as exc:
            if exc.code not in (400, 409):
                raise
            # Keep the durable payload for investigation and continue the other offers.
            with db:
                db.execute(
                    "UPDATE offers_log SET error=? WHERE id=?", (str(exc), event_id)
                )
            print(f"Deferred event {event_id}: HTTP {exc.code}", file=sys.stderr)
            continue
        if ack["event_id"] != json.loads(item["payload"])["event_id"] or ack["seq"] < 1:
            raise ValueError("Invalid acknowledgement")
        with db:
            db.execute(
                "UPDATE offers_log SET seq=?,published=?,error=NULL WHERE id=?",
                (ack["seq"], int(time.time()), event_id),
            )
            db.execute("DELETE FROM outbox WHERE id=?", (item["id"],))


def poll(db):
    while True:
        after = db.execute("SELECT seq FROM checkpoint").fetchone()[0]
        page = request(f"/offers/changes?after={after}")
        with db:
            last = after
            for event in page["events"]:
                if event["seq"] <= last:
                    raise ValueError("Unordered page")
                last = event["seq"]
                # Cursor and inbox share one transaction: any existing sequence
                # above the cursor belongs to inconsistent or mixed environment state.
                db.execute(
                    "INSERT INTO inbox(seq,payload) VALUES(?,?)",
                    (last, json.dumps(event)),
                )
            if last != page["cursor"] or len(page["events"]) != page["count"]:
                raise ValueError("Invalid page")
            db.execute("UPDATE checkpoint SET seq=?", (last,))
        if page["count"] < 100:
            break
    print(
        json.dumps(
            {
                "count": db.execute(
                    "SELECT count(*) FROM inbox WHERE status='ready'"
                ).fetchone()[0]
            }
        )
    )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--db", required=True, type=Path)
    p.add_argument("--owner", help="Run token returned by begin-run")
    sub = p.add_subparsers(dest="mode", required=True)
    for mode in ("mail", "snapshot", "seed-history"):
        sub.add_parser(mode).add_argument("source", type=Path)
    for mode in ("publish", "poll", "next", "begin-run", "end-run", "heartbeat"):
        sub.add_parser(mode)
    finish = sub.add_parser("record")
    finish.add_argument("seq", type=int)
    finish.add_argument("status", choices=["handled", "deferred"])
    finish.add_argument("proof", help="Persistent career journal reference")
    args = p.parse_args()
    os.umask(0o077)
    db = connect(args.db)
    with args.db.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        now = int(time.time())
        lease = db.execute(
            "SELECT owner FROM run_lease WHERE until>?", (now,)
        ).fetchone()
        if args.mode == "begin-run":
            ready = db.execute(
                "SELECT 1 FROM inbox WHERE status='ready' LIMIT 1"
            ).fetchone()
            owner = None
            if ready and not lease:
                owner = str(uuid.uuid4())
                with db:
                    db.execute(
                        "INSERT OR REPLACE INTO run_lease VALUES(1,?,?)",
                        (owner, now + 900),
                    )
            print(json.dumps({"owner": owner}))
            return
        if args.mode in ("heartbeat", "end-run", "next", "record") and (
            args.owner or lease or args.mode in ("heartbeat", "end-run")
        ):
            if lease is None or args.owner != lease["owner"]:
                raise ValueError("Stale or missing run token")
            with db:
                if args.mode == "end-run":
                    db.execute("DELETE FROM run_lease")
                    return
                db.execute("UPDATE run_lease SET until=?", (now + 900,))
            if args.mode == "heartbeat":
                return
        if args.mode == "seed-history":
            records = json.loads(args.source.read_text())
            with db:
                db.executemany(
                    "INSERT OR IGNORE INTO seen VALUES(?,?)",
                    ((key, row["fingerprint"]) for key, row in records.items()),
                )
            return
        if args.mode in ("mail", "snapshot"):
            ingest(db, args)
        elif args.mode == "publish":
            publish(db)
        elif args.mode == "poll":
            poll(db)
        elif args.mode == "next":
            item = db.execute(
                "SELECT payload FROM inbox WHERE status='ready' ORDER BY seq LIMIT 1"
            ).fetchone()
            print(item[0] if item else "null")
        else:
            with db:
                if (
                    not args.proof.strip()
                    or not db.execute(
                        "UPDATE inbox SET status=?,proof=? WHERE seq=? AND status='ready'",
                        (args.status, args.proof, args.seq),
                    ).rowcount
                ):
                    raise ValueError("Missing pending event or career reference")


if __name__ == "__main__":
    main()
