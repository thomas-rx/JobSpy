import unittest

from examples.career_watch import update_state


class WatchTest(unittest.TestCase):
    def test_replay_and_temporary_missing_detail(self):
        row = dict(
            id="a",
            site="indeed",
            job_url="https://example.com/a",
            company="X",
            title="AI Engineer",
            description="original",
            location="France",
        )
        old, changes = update_state({}, [row, row], "t1")
        self.assertEqual([c["change"] for c in changes], ["new"])
        next_state, changes = update_state(old, [dict(row, description=None)], "t2")
        self.assertEqual(changes, [])
        self.assertFalse(next_state["a"]["description_observed"])
        self.assertEqual(next_state["a"]["description"], "original")
        _, changes = update_state(next_state, [dict(row, description="changed")], "t3")
        self.assertEqual([c["change"] for c in changes], ["updated"])
        self.assertEqual(changes[0]["first_seen"], "t1")

    def test_exact_employer_link_merges_sources(self):
        url = "https://jobs.ashbyhq.com/acme/123"
        direct = dict(site="ashby", id="123", job_url=url, title="Engineer")
        mirror = dict(
            site="indeed",
            id="456",
            job_url="https://example.com/456",
            job_url_direct=url + "?utm_source=x",
            title="Engineer",
        )
        state, _ = update_state({}, [mirror, direct], "t")
        self.assertEqual(len(state), 1)
        self.assertEqual(len(state[url]["sources"]), 2)

    def test_read_saved_linkedin_alert(self):
        from email.message import EmailMessage
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from examples.career_watch import linkedin_alerts

        msg = EmailMessage()
        msg["From"] = "LinkedIn <jobalerts-noreply@linkedin.com>"
        msg.set_content(
            '<a href="https://www.linkedin.com/comm/jobs/view/12345/?tracking=abc">AI Engineer</a>'
            '<a href="https://other.example/jobs/view/456/">AI Engineer</a>',
            subtype="html",
        )
        with TemporaryDirectory() as folder:
            path = Path(folder)
            (path / "alert.eml").write_bytes(msg.as_bytes())
            offers, report = linkedin_alerts(path)
        self.assertEqual(report["files"], 1)
        self.assertEqual([r["id"] for r in offers], ["li-12345"])
