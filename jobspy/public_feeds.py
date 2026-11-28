"""Read-only public job boards. ATS searches are scoped to named employer boards."""

from __future__ import annotations

import html
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

from requests import RequestException

from jobspy.model import JobPost, Location, Scraper, ScraperInput
from jobspy.util import RequestsRotating, create_session, description_fields, utc_date


def folded(text: str) -> str:
    return "".join(
        c
        for c in unicodedata.normalize("NFKD", text.casefold())
        if not unicodedata.combining(c)
    )


def epoch(text: str | None) -> float | None:
    return (
        datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
        if text
        else None
    )


@dataclass
class Posting:
    key: str
    title: str
    company: str
    url: str
    place: str
    posted: float | None
    body: str | None = None
    apply: str | None = None
    remote: bool | None = None
    detail: str | None = None


class PublicFeed(Scraper):
    source: str
    defaults: tuple[str, ...]

    def listings(self, board: str) -> Iterator[Posting]:
        raise NotImplementedError

    def get(self, url: str, **params: str | int) -> Any:  # noqa: ANN401
        response = self.session.get(url, params=params)
        response.raise_for_status()
        return response.json()

    def hydrate(self, row: Posting) -> None:
        pass

    def scrape(self, scraper_input: ScraperInput) -> list[JobPost]:
        q = self.query = scraper_input
        self.session = create_session(RequestsRotating(q.proxies), q)
        boards = [
            item.split(":", 1)[1]
            for item in q.employer_boards
            if item.startswith(self.source + ":")
        ]
        rows: list[JobPost] = []
        seen: set[str] = set()
        failures = 0
        terms = folded(q.search_term or "").split()
        try:
            if q.job_type or q.easy_apply:
                self.fail(
                    "job_type and easy_apply filters are unsupported by this feed"
                )
                return []
            for board in boards or self.defaults:
                try:
                    for row in self.listings(board):
                        if not all(word in folded(row.title) for word in terms):
                            continue
                        if folded(q.location or "") not in folded(row.place):
                            continue
                        if q.is_remote and not row.remote:
                            continue
                        if q.hours_old is not None and (
                            not row.posted
                            or row.posted
                            < datetime.now(timezone.utc).timestamp()
                            - 3600 * q.hours_old
                        ):
                            continue
                        uid = f"{self.source}:{board}:{row.key}"
                        if uid in seen:
                            continue
                        seen.add(uid)
                        if len(seen) <= q.offset:
                            continue
                        if q.fetch_description:
                            try:
                                self.hydrate(row)
                            except (RequestException, ValueError, KeyError) as exc:
                                self.warn(f"{uid}: description unavailable: {exc}")
                        fields = description_fields(
                            row.body if q.fetch_description else None,
                            q.description_format,
                        )
                        rows.append(
                            JobPost.model_validate(
                                dict(
                                    id=uid,
                                    title=row.title,
                                    company=row.company,
                                    job_url=row.url,
                                    job_url_direct=row.apply,
                                    location=Location(city=row.place),
                                    date_posted=utc_date(row.posted),
                                    is_remote=row.remote,
                                    **fields,
                                )
                            )
                        )
                        if len(rows) >= q.results_wanted:
                            return rows
                except (RequestException, ValueError, KeyError, TypeError) as exc:
                    failures += 1
                    self.warn(f"{board}: {exc}")
            if failures == len(boards or self.defaults) and not rows:
                self.fail("All public feeds failed: " + "; ".join(self.warnings))
            return rows
        finally:
            self.session.close()


class Greenhouse(PublicFeed):
    source = "greenhouse"
    defaults = ("cloudflare", "stripe")

    def listings(self, board: str) -> Iterator[Posting]:
        data = self.get(
            f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs",
            content=str(
                bool(self.query.fetch_description or self.query.location)
            ).lower(),
        )
        for j in data["jobs"]:
            places = [
                j["location"]["name"],
                *(o.get("location") for o in j.get("offices", [])),
            ]
            yield Posting(
                str(j["id"]),
                j["title"],
                j.get("company_name") or board,
                j["absolute_url"],
                " / ".join(dict.fromkeys(p for p in places if p)),
                epoch(j.get("first_published")),
                html.unescape(j.get("content") or ""),
                remote=True if "remote" in folded(j["location"]["name"]) else None,
            )


class Lever(PublicFeed):
    source = "lever"
    defaults = ("spotify",)

    def listings(self, board: str) -> Iterator[Posting]:
        offset = 0
        previous_pages: set[tuple[str, ...]] = set()
        while True:
            jobs = self.get(
                f"https://api.lever.co/v0/postings/{board}",
                mode="json",
                limit=100,
                skip=offset,
            )
            signature = tuple(j["id"] for j in jobs)
            if signature in previous_pages:
                self.warn(f"{board}: repeated page; stopped pagination")
                return
            previous_pages.add(signature)
            for j in jobs:
                category = j["categories"]
                sections = [
                    j.get("description"),
                    *(
                        f"<h3>{html.escape(s['text'])}</h3><ul>{s['content']}</ul>"
                        for s in j.get("lists", [])
                    ),
                    j.get("additional"),
                ]
                yield Posting(
                    j["id"],
                    j["text"],
                    board,
                    j["hostedUrl"],
                    " / ".join(
                        filter(None, [category.get("location"), j.get("country")])
                    ),
                    (j.get("createdAt") or 0) / 1000,
                    "\n".join(filter(None, sections)),
                    j.get("applyUrl"),
                    j.get("workplaceType") == "remote",
                )
            if len(jobs) < 100:
                return
            offset += len(jobs)


class Ashby(PublicFeed):
    source = "ashby"
    defaults = ("wealthsimple", "Linear")

    def listings(self, board: str) -> Iterator[Posting]:
        for j in self.get(f"https://api.ashbyhq.com/posting-api/job-board/{board}")[
            "jobs"
        ]:
            if not j.get("isListed", True):
                continue
            places = [
                j["location"],
                *[p.get("location") for p in j.get("secondaryLocations", [])],
            ]
            country = (
                (j.get("address") or {}).get("postalAddress", {}).get("addressCountry")
            )
            if country:
                places.append(country)
            yield Posting(
                j.get("id") or j["jobUrl"].split("/")[-1],
                j["title"],
                board,
                j["jobUrl"],
                " / ".join(dict.fromkeys(p for p in places if p)),
                epoch(j.get("publishedAt")),
                j.get("descriptionHtml"),
                j.get("applyUrl"),
                j.get("isRemote"),
            )


class SmartRecruiters(PublicFeed):
    source = "smartrecruiters"
    defaults = ("Ubisoft2", "AlterSolutions")

    def listings(self, board: str) -> Iterator[Posting]:
        base = f"https://api.smartrecruiters.com/v1/companies/{board}/postings"
        offset = 0
        while True:
            data = self.get(base, offset=offset, limit=100)
            for j in data["content"]:
                key = str(j["id"])
                place = j["location"]
                yield Posting(
                    key,
                    j["name"],
                    j["company"]["name"],
                    f"https://jobs.smartrecruiters.com/{board}/{key}",
                    place.get("fullLocation") or place.get("city", ""),
                    epoch(j.get("releasedDate")),
                    remote=place.get("remote"),
                    detail=f"{base}/{quote(key, safe='')}",
                )
            offset += len(data["content"])
            if not data["content"] or offset >= data["totalFound"]:
                return

    def hydrate(self, row: Posting) -> None:
        assert row.detail
        j = self.get(row.detail)
        row.url = j["postingUrl"]
        row.apply = j.get("applyUrl")
        row.body = "\n".join(
            section["text"]
            for section in j["jobAd"]["sections"].values()
            if section and section.get("text")
        )


class Arbeitnow(PublicFeed):
    source = "arbeitnow"
    defaults = ("public",)

    def listings(self, board: str) -> Iterator[Posting]:
        page = 1
        while True:
            data = self.get("https://www.arbeitnow.com/api/job-board-api", page=page)
            if data["meta"]["current_page"] != page:
                self.warn("Unexpected page number; stopped pagination")
                return
            for j in data["data"]:
                yield Posting(
                    j["slug"],
                    j["title"],
                    j["company_name"],
                    j["url"],
                    j["location"],
                    j.get("created_at"),
                    j.get("description"),
                    remote=j.get("remote"),
                )
            if not data["data"] or not data["links"].get("next"):
                return
            page += 1
