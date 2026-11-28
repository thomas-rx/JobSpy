"""Collect bilingual engineering openings and publish a versioned local snapshot."""

import argparse
import csv
import fcntl
import hashlib
import json
import os
import re
import tempfile
import unicodedata
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from jobspy import scrape_jobs
from jobspy.records import records

BOARDS = [
    "greenhouse:stripe",
    "greenhouse:cloudflare",
    "smartrecruiters:Ubisoft2",
    "smartrecruiters:AlterSolutions",
    "ashby:wealthsimple",
    "ashby:Linear",
    "lever:spotify",
]
ATS = ("ashby", "greenhouse", "smartrecruiters", "lever")
MARKETS = [("Montréal", "canada"), ("France", "france"), ("Canada", "canada")]
QUERIES = [
    "forward deployed engineer",
    "AI engineer",
    "ingénieur intelligence artificielle",
]
ROLE = re.compile(
    r"\b(ai|ia|ml|llm|genai|agentic|agentique|forward deployed|machine learning|intelligence artificielle|artificial intelligence)\b"
)
TECH = re.compile(r"engineer|ingenieur|develop|research|architect|scientist|recherche")
FIELDS = [
    "id",
    "site",
    "title",
    "company",
    "location",
    "date_posted",
    "description",
    "job_url",
    "job_url_direct",
]
HOSTS = (
    "jobs.lever.co",
    "jobs.ashbyhq.com",
    "jobs.smartrecruiters.com",
    "job-boards.greenhouse.io",
    "boards.greenhouse.io",
)


def fold(text):
    return "".join(
        c
        for c in unicodedata.normalize("NFKD", text.casefold())
        if not unicodedata.combining(c)
    )


def canonical(url):
    u = urlsplit(url)
    query = sorted(
        (k, v)
        for k, v in parse_qsl(u.query)
        if not k.startswith("utm_") and k not in {"gh_src", "source", "trk"}
    )
    return urlunsplit(
        (u.scheme.lower(), u.netloc.lower(), u.path.rstrip("/"), urlencode(query), "")
    )


def collect():
    offers, diagnostics = [], []
    unavailable = set()
    for location, country in MARKETS:
        searches = [(ATS, None)] + [
            ((site,), q) for site in ("indeed", "linkedin") for q in QUERIES
        ]
        for sites, query in searches:
            if sites[0] in unavailable:
                diagnostics.append(
                    dict(
                        sites=sites,
                        location=location,
                        query=query,
                        skipped="rate limit",
                    )
                )
                continue
            start = monotonic()
            df = scrape_jobs(
                site_name=sites,
                employer_boards=BOARDS,
                location=location,
                country_indeed=country,
                search_term=query,
                results_wanted=150 if not query else 5,
                fetch_description=True,
                verbose=0,
            )
            diagnostics.append(
                dict(
                    location=location,
                    sites=sites,
                    query=query,
                    rows=len(df),
                    seconds=round(monotonic() - start, 2),
                    **df.attrs,
                )
            )
            for site in sites:
                messages = [
                    df.attrs.get("errors", {}).get(site, ""),
                    *df.attrs.get("warnings", {}).get(site, []),
                ]
                if any("429" in message for message in messages):
                    unavailable.add(site)
            for row in records(df, FIELDS):
                title = fold(row["title"])
                if ROLE.search(title) and TECH.search(title):
                    row["search_market"] = location
                    offers.append(row)
    return offers, diagnostics


def identity(row):
    if row["site"] in ATS:
        return canonical(row["job_url"])
    direct = row.get("job_url_direct") or ""
    if urlsplit(direct).hostname in HOSTS:
        return canonical(direct)
    return row.get("id") or canonical(row["job_url"])


def update_state(previous, rows, timestamp):
    state = dict(previous)
    groups = {}
    for row in rows:
        groups.setdefault(identity(row), []).append(row)
    changes = []
    for key, matches in groups.items():
        old = previous.get(key, {})
        # Prefer the employer's own publication, then the most detailed result.
        row = max(
            matches, key=lambda r: (r["site"] in ATS, len(r.get("description") or ""))
        )
        offer = {k: str(v) for k, v in row.items() if v is not None}
        offer["official_url"] = (
            offer["job_url"]
            if row["site"] in ATS
            else offer.get("job_url_direct")
            if urlsplit(offer.get("job_url_direct", "")).hostname in HOSTS
            else None
        )
        offer["description_observed"] = bool(offer.get("description"))
        if not offer["description_observed"] and old.get("description"):
            offer["description"] = old["description"]
        payload = [
            offer.get(k)
            for k in ("title", "company", "location", "date_posted", "description")
        ]
        digest = hashlib.sha256(
            json.dumps(payload, ensure_ascii=False).encode()
        ).hexdigest()
        sources = {
            r["site"] + ":" + str(r.get("id") or r["job_url"]): r["job_url"]
            for r in matches
        }
        offer.update(
            key=key,
            fingerprint=digest,
            first_seen=old.get("first_seen", timestamp),
            last_seen=timestamp,
            sources={**old.get("sources", {}), **sources},
        )
        offer["search_markets"] = sorted({r.get("search_market", "") for r in matches})
        offer.pop("search_market", None)
        state[key] = offer
        if old.get("fingerprint") != digest:
            changes.append({"change": "updated" if old else "new", **offer})
    return state, changes


def run(root):
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        latest = root / "latest"
        old = (
            json.loads((latest / "state.json").read_text())
            if latest.is_symlink()
            else {}
        )
        start = monotonic()
        rows, diagnostics = collect()
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        state, changes = update_state(old, rows, stamp)
        current = sorted(
            (r for r in state.values() if r["last_seen"] == stamp),
            key=lambda r: ("montreal" not in fold(r.get("location", "")), r["title"]),
        )
        summary = dict(
            snapshot=stamp,
            seconds=round(monotonic() - start, 2),
            observations=len(rows),
            distinct=len(current),
            descriptions=sum(r["description_observed"] for r in current),
            changes=dict(Counter(r["change"] for r in changes)),
            queries=diagnostics,
        )
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            stage = Path(tmp) / "snapshot"
            stage.mkdir()
            for name, data in [
                ("state", state),
                ("changes", changes),
                ("offers", current),
                ("report", summary),
            ]:
                (stage / f"{name}.json").write_text(
                    json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n"
                )
            with (stage / "offers.csv").open("w", newline="") as out:
                writer = csv.DictWriter(
                    out,
                    fieldnames=[
                        "site",
                        "id",
                        "title",
                        "company",
                        "location",
                        "date_posted",
                        "official_url",
                        "job_url",
                        "description_observed",
                        "description",
                    ],
                    extrasaction="ignore",
                )
                writer.writeheader()
                writer.writerows(current)
            stage.rename(root / stamp)
            link = Path(tmp) / "latest"
            link.symlink_to(stamp)
            os.replace(link, latest)
        print(json.dumps({k: v for k, v in summary.items() if k != "queries"}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    run(parser.parse_args().output.resolve())
