"""Entry point for the two Mac LaunchAgents; flush the outbox even after a partial collect."""

import json
import os
import subprocess
import sys
from pathlib import Path

base = Path.home() / "Library/Application Support/JobSpy"
here = Path(__file__).resolve().parent
repo = here.parents[1]
os.umask(0o077)
env = {**os.environ, **json.loads((base / "production.json").read_text())}


def run(argv):
    subprocess.run(argv, env=env, check=True)


def feed(*args):
    run([sys.executable, here / "feed.py", "--db", base / "producer.sqlite", *args])


mode = sys.argv[1]
if mode not in ("mail", "snapshot"):
    sys.exit("Expected mail or snapshot")
try:
    if mode == "mail":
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
        feed(mode, root / "latest")
finally:
    feed("publish")
