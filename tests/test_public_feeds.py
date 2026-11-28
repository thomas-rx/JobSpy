import unittest
from unittest.mock import patch

from jobspy import scrape_jobs
from jobspy.model import PUBLIC_FEEDS, ScraperInput
from jobspy.public_feeds import Ashby, Lever


def vacancy(key, place="Montréal", listed=True):
    return dict(
        id=key,
        title="AI Engineer",
        location=place,
        isListed=listed,
        publishedAt="2025-06-01T12:00:00Z",
        jobUrl=f"https://example.com/{key}",
        descriptionHtml="<p>First</p><p>Last</p>",
        isRemote=True,
    )


class PublicFeedTests(unittest.TestCase):
    def test_filter_deduplicate_offset_and_full_text(self):
        payload = {
            "jobs": [
                vacancy("hidden", listed=False),
                vacancy("other", "Paris"),
                vacancy("a"),
                vacancy("a"),
                vacancy("b"),
            ]
        }
        with patch.object(Ashby, "get", return_value=payload):
            df = scrape_jobs(
                site_name="ashby",
                employer_boards=["ashby:example"],
                location="montreal",
                search_term="ai engineer",
                offset=1,
                fetch_description=True,
                description_format="plain",
            )
        self.assertEqual(df.id.tolist(), ["ashby:example:b"])
        self.assertEqual(df.description.tolist(), ["First Last"])

    def test_one_board_down_preserves_other_boards(self):
        with patch.object(
            Ashby,
            "get",
            side_effect=[ValueError("unavailable"), {"jobs": [vacancy("a")]}],
        ):
            df = scrape_jobs(
                site_name="ashby", employer_boards=["ashby:bad", "ashby:good"]
            )
        self.assertEqual(len(df), 1)
        self.assertIn("ashby", df.attrs["warnings"])
        self.assertFalse(df.attrs["errors"])

    def test_repeated_lever_page_stops(self):
        row = dict(
            id="a", text="Engineer", categories={}, hostedUrl="https://example.com/a"
        )
        with patch.object(Lever, "get", return_value=[row] * 100) as get:
            df = scrape_jobs(site_name="lever", search_term="unmatched")
        self.assertTrue(df.empty)
        self.assertEqual(get.call_count, 2)
        self.assertIn("lever", df.attrs["warnings"])

    def test_invalid_board_and_defaults(self):
        with self.assertRaises(ValueError):
            scrape_jobs(site_name="ashby", employer_boards=["ashby:../bad"])
        self.assertTrue(PUBLIC_FEEDS.isdisjoint(ScraperInput().site_name))
