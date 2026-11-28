"""System timer entry point. Dispatch one asynchronous career run only for a nonempty inbox."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--reader", type=Path, required=True)
    parser.add_argument(
        "wake",
        nargs=argparse.REMAINDER,
        help="Executable and arguments for the Muse on-demand trigger",
    )
    args = parser.parse_args()
    command = args.wake
    if command[:1] == ["--"]:
        command = command[1:]
    if not command or not Path(command[0]).is_absolute():
        parser.error("Supply the absolute path to the routine trigger")
    reader = json.loads(args.reader.read_text())
    feed = [
        sys.executable,
        str(Path(__file__).with_name("feed.py")),
        "--db",
        str(args.db),
    ]
    env = {**os.environ, **{key: reader[key] for key in ("FEED_URL", "READ_TOKEN")}}
    # A failed HTTP request must not strand previously queued jobs.
    poll = subprocess.run(feed + ["poll"], env=env, stdout=subprocess.DEVNULL)
    lease = json.loads(subprocess.check_output(feed + ["begin-run"]))
    if lease["owner"] is None:
        return poll.returncode
    # The handler inherits the claim; require a heartbeat for a long-running job.
    # If dispatch times out, its outcome is ambiguous. Lease expiration permits recovery.
    job_env = {
        **os.environ,
        "JOBSPY_RUN_OWNER": lease["owner"],
        "JOBSPY_INBOX": str(args.db),
    }
    subprocess.run(command, env=job_env, timeout=60, check=True)
    return poll.returncode


if __name__ == "__main__":
    sys.exit(main())
