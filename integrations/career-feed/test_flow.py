"""Integration check against an isolated, empty staging API, never a live employer."""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from email.message import EmailMessage
from pathlib import Path

from feed import request


def run():
    if os.environ.get("FEED_TEST_ENV") != "staging":
        raise RuntimeError("Requires an isolated staging database")
    assert request("/offers/changes?after=0")["count"] == 0
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)

        def cmd(mode, *args, consumer=False, check=True, owner=None):
            db = root / ("consumer.db" if consumer else "producer.db")
            return subprocess.run(
                [
                    sys.executable,
                    str(Path(__file__).with_name("feed.py")),
                    "--db",
                    str(db),
                    *(["--owner", owner] if owner else []),
                    mode,
                    *map(str, args),
                ],
                check=check,
                capture_output=True,
                text=True,
            )

        def mail(id):
            msg = EmailMessage()
            msg["From"] = "jobalerts-noreply@linkedin.com"
            msg.set_content(
                f'<a href="https://www.linkedin.com/jobs/view/{id}">AI Engineer</a>',
                subtype="html",
            )
            (root / f"{id}.eml").write_bytes(msg.as_bytes())

        def pending():
            return json.loads(cmd("poll", consumer=True).stdout)["count"]

        mail(100)
        cmd("mail", root)
        cmd("publish")
        assert pending() == 0
        mail(101)
        cmd("mail", root)
        with sqlite3.connect(root / "producer.db") as db:
            payload = db.execute("SELECT payload FROM outbox").fetchone()[0]
        saved = os.environ["WRITE_TOKEN"]
        try:
            os.environ["WRITE_TOKEN"] = os.environ["READ_TOKEN"]
            assert cmd("publish", check=False).returncode
        finally:
            os.environ["WRITE_TOKEN"] = saved
        ack = request("/offers/events", payload)
        cmd("publish")  # producer restarts after server accepted, before local ack
        assert pending() == 1 and request("/offers/changes?after=0")["count"] == 1
        owner = json.loads(cmd("begin-run", consumer=True).stdout)["owner"]
        assert (
            owner
            and json.loads(cmd("begin-run", consumer=True).stdout)["owner"] is None
        )
        assert cmd("next", consumer=True, owner="stale", check=False).returncode
        old = json.loads(cmd("next", consumer=True, owner=owner).stdout)
        # Simulate lease expiry after a crash, while the career decision is still outstanding.
        with sqlite3.connect(root / "consumer.db") as db:
            db.execute("UPDATE run_lease SET until=0")
        replacement = json.loads(cmd("begin-run", consumer=True).stdout)["owner"]
        assert replacement and replacement != owner
        assert cmd(
            "record",
            old["seq"],
            "handled",
            "invalid",
            consumer=True,
            owner=owner,
            check=False,
        ).returncode
        owner = replacement
        mail(102)
        cmd("mail", root)
        cmd("publish")
        assert pending() == 2
        cmd(
            "record",
            old["seq"],
            "deferred",
            "test:blocked:101",
            consumer=True,
            owner=owner,
        )
        new = json.loads(cmd("next", consumer=True, owner=owner).stdout)
        assert new["seq"] > old["seq"] and new["key"] == "li-102"
        cmd(
            "record",
            new["seq"],
            "handled",
            "test:qualification:102",
            consumer=True,
            owner=owner,
        )
        cmd("end-run", consumer=True, owner=owner)
        cmd("mail", root)
        cmd("publish")
        assert pending() == 0
        assert ack["seq"] == old["seq"]
        print(
            "PASS baseline, read/write isolation, durable retry, duplicate POST, second offer during handling, deferral, checkpoint and restart"
        )


if __name__ == "__main__":
    run()
