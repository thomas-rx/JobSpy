"""Install the same two LaunchAgents for the logged-in Mac user, with reversible plists."""

import argparse
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument("--recipient", help="LinkedIn alert email alias on initial install")
p.add_argument(
    "--history",
    type=Path,
    help="Previous career_watch state.json to seed without publication",
)
args = p.parse_args()
os.umask(0o077)
base = Path.home() / "Library/Application Support/JobSpy"
agents = Path.home() / "Library/LaunchAgents"
here = Path(__file__).resolve().parent
python = here.parents[1] / ".venv/bin/python"
if not python.is_file() or not (base / "production.json").is_file():
    sys.exit("Set up the JobSpy virtualenv and deploy the production Worker first.")
base.mkdir(parents=True, exist_ok=True)
agents.mkdir(parents=True, exist_ok=True)
if args.recipient:
    (base / "mail-recipient").write_text(args.recipient.strip() + "\n")
if not (base / "mail-recipient").is_file():
    sys.exit("Missing --recipient")
folder = base / "linkedin-alerts"
folder.mkdir(exist_ok=True)
if args.history:
    subprocess.run(
        [
            python,
            here / "feed.py",
            "--db",
            base / "producer.sqlite",
            "seed-history",
            args.history,
        ],
        check=True,
    )
subprocess.run(
    [python, here / "feed.py", "--db", base / "producer.sqlite", "mail", folder],
    check=True,
)
domain = f"gui/{os.getuid()}"
for mode, slug, interval in [
    ("mail", "linkedin-alerts", 300),
    ("snapshot", "markets", 900),
]:
    label = "fr.xrths.jobspy." + slug
    path = agents / (label + ".plist")
    cfg = dict(
        Label=label,
        RunAtLoad=True,
        StartInterval=interval,
        ProgramArguments=[str(python), str(here / "mac_cycle.py"), mode],
        StandardOutPath=str(base / (slug + ".log")),
        StandardErrorPath=str(base / (slug + ".err")),
        EnvironmentVariables={
            "PYTHONUNBUFFERED": "1",
            "PATH": "/opt/homebrew/bin:/usr/bin:/bin",
        },
    )
    installed = (
        subprocess.run(
            ["launchctl", "print", domain + "/" + label], capture_output=True
        ).returncode
        == 0
    )
    if path.exists() and plistlib.loads(path.read_bytes()) == cfg and installed:
        continue
    if path.exists():
        backup = base / (label + ".before-feed.plist")
        if not backup.exists():
            shutil.copy2(path, backup)
    if installed:
        subprocess.run(["launchctl", "bootout", domain + "/" + label], check=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(plistlib.dumps(cfg))
    tmp.replace(path)
    subprocess.run(["launchctl", "bootstrap", domain, str(path)], check=True)
