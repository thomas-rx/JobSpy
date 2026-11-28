"""Provision one personal Cloudflare environment, with secrets generated on the Mac."""

import json
import os
import re
import secrets
import subprocess
import sys
from pathlib import Path

stage = sys.argv[1]
if stage not in ("staging", "production"):
    sys.exit("Expected staging or production")
os.umask(0o077)
account = os.environ["CLOUDFLARE_ACCOUNT_ID"]
profile = os.environ["WRANGLER_PROFILE"]
os.chdir(Path(__file__).resolve().parent)
name = "jobspy-career-feed-" + stage
private = Path.home() / "Library/Application Support/JobSpy"
private.mkdir(mode=0o700, parents=True, exist_ok=True)
credentials = private / (stage + ".json")


def cli(*args, data=None):
    return subprocess.run(
        ["npx", "--yes", "wrangler@4", *args, "--profile", profile],
        input=data,
        text=True,
        stdout=subprocess.PIPE,
        check=True,
    ).stdout


db = next(
    (row for row in json.loads(cli("d1", "list", "--json")) if row["name"] == name),
    None,
)
if db is None:
    cli("d1", "create", name)
    db = next(
        row for row in json.loads(cli("d1", "list", "--json")) if row["name"] == name
    )
cfg = Path("wrangler.remote." + stage + ".json")
cfg.write_text(
    json.dumps(
        dict(
            name=name,
            main="worker.mjs",
            account_id=account,
            workers_dev=True,
            compatibility_date="2026-05-01",
            d1_databases=[
                dict(binding="DB", database_name=name, database_id=db["uuid"])
            ],
        )
    )
)
cli("d1", "execute", "DB", "--remote", "--file", "schema.sql", "--config", str(cfg))
if not credentials.exists():
    credentials.write_text(
        json.dumps(
            {key: secrets.token_urlsafe(36) for key in ("READ_TOKEN", "WRITE_TOKEN")}
        )
    )
settings = json.loads(credentials.read_text())
deployed = cli("deploy", "--config", str(cfg))
url = re.search(r"https://[\w.-]+\.workers\.dev", deployed)
if not url:
    raise RuntimeError("Unable to identify deployment URL")
cli(
    "secret",
    "bulk",
    "--config",
    str(cfg),
    data=json.dumps({k: settings[k] for k in ("READ_TOKEN", "WRITE_TOKEN")}),
)
settings["FEED_URL"] = url[0]
tmp = credentials.with_suffix(".tmp")
tmp.write_text(json.dumps(settings))
tmp.replace(credentials)
print(deployed)

reader = private / (stage + "-reader.json")
tmp = reader.with_suffix(".tmp")
tmp.write_text(json.dumps({key: settings[key] for key in ("FEED_URL", "READ_TOKEN")}))
tmp.replace(reader)
