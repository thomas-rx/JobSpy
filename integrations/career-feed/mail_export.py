"""Export matching Himalaya envelopes, preserving read flags and per-mailbox progress."""

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from email.parser import BytesHeaderParser
from email.utils import parseaddr
from pathlib import Path

SENDERS = {"jobalerts-noreply@linkedin.com", "jobs-noreply@linkedin.com"}


def collect(folder, recipient):
    if not re.fullmatch(r"[\w.+-]+@[\w.-]+", recipient):
        raise ValueError("Invalid recipient")
    os.umask(0o077)
    folder.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(folder.parent / "mail-cache.sqlite")
    db.execute("CREATE TABLE IF NOT EXISTS cache(envelope TEXT PRIMARY KEY, file TEXT)")
    cli = ["/opt/homebrew/bin/himalaya", "-a", "icloud"]
    query = f"to {recipient} and (from jobalerts-noreply@linkedin.com or from jobs-noreply@linkedin.com)"
    errors = []
    for mailbox in ("INBOX", "archive"):
        matched = downloaded = created = 0
        page = 1
        try:
            while True:
                raw = subprocess.check_output(
                    cli
                    + [
                        "--json",
                        "envelope",
                        "search",
                        "-m",
                        mailbox,
                        "-s",
                        "50",
                        "-p",
                        str(page),
                        query,
                    ],
                    timeout=90,
                )
                data = json.loads(raw)
                rows = data if isinstance(data, list) else data["envelopes"]
                for row in rows:
                    matched += 1
                    # UID plus stable envelope metadata distinguishes UID reuse after mailbox recreation.
                    key = json.dumps(
                        [
                            mailbox,
                            row["id"],
                            row.get("date"),
                            row.get("subject"),
                            row.get("from"),
                        ],
                        sort_keys=True,
                    )
                    cached = db.execute(
                        "SELECT file FROM cache WHERE envelope=?", (key,)
                    ).fetchone()
                    if cached and (folder / cached[0]).is_file():
                        continue
                    body = subprocess.check_output(
                        cli
                        + ["message", "read", "-m", mailbox, "--raw", str(row["id"])],
                        timeout=90,
                    )
                    downloaded += 1
                    if (
                        parseaddr(BytesHeaderParser().parsebytes(body).get("From", ""))[
                            1
                        ].lower()
                        not in SENDERS
                    ):
                        continue
                    name = hashlib.sha256(body).hexdigest() + ".eml"
                    if not (folder / name).exists():
                        with tempfile.NamedTemporaryFile(
                            dir=folder, suffix=".part", delete=False
                        ) as tmp:
                            tmp.write(body)
                        os.replace(tmp.name, folder / name)
                        created += 1
                    with db:
                        db.execute(
                            "INSERT OR REPLACE INTO cache VALUES(?,?)", (key, name)
                        )
                if len(rows) < 50:
                    break
                page += 1
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            errors.append(f"{mailbox}: {type(exc).__name__}")
        print(f"{mailbox}: {matched} matched, {downloaded} downloaded, {created} new")
    if errors:
        raise RuntimeError(", ".join(errors))


if __name__ == "__main__":
    collect(Path(sys.argv[1]), sys.argv[2])
