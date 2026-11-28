"""Entry point for the two Mac LaunchAgents; flush the outbox even after a partial collect."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

base = Path.home() / "Library/Application Support/JobSpy"
here = Path(__file__).resolve().parent
repo = here.parents[1]
os.umask(0o077)
settings = json.loads((base / "production.json").read_text())


def run(argv, env=None):
    subprocess.run(argv, env=env, check=True)


def feed(*args):
    env = None
    if args[0] == "publish":
        env = {**os.environ, **{k: settings[k] for k in ("FEED_URL", "WRITE_TOKEN")}}
    run(
        [sys.executable, here / "feed.py", "--db", base / "producer.sqlite", *args], env
    )


mode = sys.argv[1]
if mode not in ("mail", "snapshot"):
    sys.exit("Expected mail or snapshot")
try:
    if mode == "mail":
        history = base / "state.json"
        marker = base / "historical-state.sha256"
        if history.is_file():
            try:
                digest = hashlib.sha256(history.read_bytes()).hexdigest()
                if not marker.exists() or marker.read_text().strip() != digest:
                    feed("seed-history", history)
                    tmp = marker.with_suffix(".tmp")
                    tmp.write_text(digest + "\n")
                    tmp.replace(marker)
            except (OSError, subprocess.CalledProcessError) as exc:
                print(f"Historical import pending: {exc}", file=sys.stderr)
        try:
            run(
                [
                    sys.executable,
                    here / "mail_export.py",
                    base / "linkedin-alerts",
                    (base / "mail-recipient").read_text().strip(),
                ]
            )
        finally:
            feed(mode, base / "linkedin-alerts")
    else:
        # Snapshot-only ATS/Indeed collection. LinkedIn has its own independent cadence.
        empty = base / "empty-alerts"
        empty.mkdir(exist_ok=True)
        root = base / "snapshots"
        run(
            [
                sys.executable,
                repo / "examples/career_watch.py",
                "--output",
                root,
                "--linkedin-alerts",
                empty,
            ]
        )
        with sqlite3.connect(base / "producer.sqlite") as db:
            tracked = db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='snapshots'"
            ).fetchone()
            done = (
                {row[0] for row in db.execute("SELECT name FROM snapshots")}
                if tracked
                else set()
            )
        for snapshot in sorted(root.glob("[0-9]*Z")):
            if snapshot.name not in done:
                feed(mode, snapshot)
finally:
    feed("publish")
