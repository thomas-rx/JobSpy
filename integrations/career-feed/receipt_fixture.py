"""Localhost-only staging ATS; records PDF hashes and receipts, discards PDF bytes."""

import hashlib
import os
import sqlite3
import sys
import uuid
from contextlib import closing
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

FORM = b"""<!doctype html><meta charset="utf-8"><title>JobSpy staging ATS</title>
<h1>AI Solutions Engineer - Montreal - TEST</h1><p>Controlled test employer.
Implement and deploy AI solutions with customers. Employer sponsorship available.
This fixture accepts a test PDF. No application leaves this Mac.</p>
<form method="post" enctype="multipart/form-data">
<label>Test CV (PDF) <input type="file" name="cv" accept=".pdf" required></label>
<button>Submit test application</button></form>"""


class Fixture(BaseHTTPRequestHandler):
    def reply(self, status, body):
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/jobs/102":
            self.reply(200, FORM)
        elif self.path == "/jobs/101":
            self.reply(410, b"Staging job closed; continue to the next offer.")
        else:
            self.reply(404, b"Unknown fixture")

    def do_POST(self):
        if self.path != "/jobs/102":
            return self.reply(404, b"Unknown fixture")
        if self.headers.get("Host") not in (
            "127.0.0.1:37943",
            "localhost:37943",
        ) or self.headers.get("Origin") not in (
            "http://127.0.0.1:37943",
            "http://localhost:37943",
        ):
            return self.reply(403, b"Local form required")
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length <= 8_000_000:
            return self.reply(413, b"Invalid size")
        header = self.headers["Content-Type"]
        msg = BytesParser(policy=policy.default).parsebytes(
            f"Content-Type: {header}\r\n\r\n".encode() + self.rfile.read(length)
        )
        pdfs = [
            part.get_payload(decode=True)
            for part in msg.iter_parts()
            if part.get_param("name", header="content-disposition") == "cv"
        ]
        if len(pdfs) != 1 or not pdfs[0].startswith(b"%PDF-"):
            return self.reply(422, b"PDF required")
        digest = hashlib.sha256(pdfs[0]).hexdigest()
        with closing(sqlite3.connect(database)) as db, db:
            db.execute(
                "INSERT OR IGNORE INTO receipt VALUES(?,?,?,CURRENT_TIMESTAMP)",
                ("102", digest, str(uuid.uuid4())),
            )
            saved, receipt = db.execute(
                "SELECT hash,id FROM receipt WHERE job='102'"
            ).fetchone()
        if saved != digest:
            return self.reply(409, b"Already submitted with another PDF")
        self.reply(
            200,
            f"<h1>Staging receipt {receipt}</h1><p>PDF SHA-256 {saved}</p>".encode(),
        )


if __name__ == "__main__":
    os.umask(0o077)
    database = Path(sys.argv[1])
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS receipt(job TEXT PRIMARY KEY,hash TEXT,id TEXT,created TEXT)"
        )
    ThreadingHTTPServer(("127.0.0.1", 37943), Fixture).serve_forever()
