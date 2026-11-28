# Career offer feed

The Mac publishes France and Canada offers. The Worker assigns each change a sequence number. Muse owns qualification, CV generation, submission, receipts, and employer follow-up.

## Cloudflare

Set CLOUDFLARE_ACCOUNT_ID and WRANGLER_PROFILE for your account. Run `python3 deploy.py staging` and then `python3 deploy.py production` with the authorized personal Wrangler profile. Each environment has a separate D1 database and independent reader and writer credentials. Keep the generated environment files in the user's private JobSpy application-support folder. Give Muse only FEED_URL and READ_TOKEN for the corresponding environment.

POST /offers/events accepts a bearer writer token and one offer event. Its stable event_id allows replay after a lost reply. GET /offers/changes?after=N accepts a bearer reader token and returns up to 100 events in ascending order. The count covers that page. The feed contains job metadata. Keep CVs, private employer correspondence and application receipts in the career journal.

## Mac producers

Install or reconcile from the Mac with `python3 install_mac.py --recipient EMAIL --history /path/to/prior/state.json`. Existing setup can use `python3 install_mac.py` to reconcile without replacing matching jobs. The scheduled entry points are `mac_cycle.py mail` every five minutes and `mac_cycle.py snapshot` every fifteen minutes. Use the repository virtualenv. Himalaya checks both INBOX and the archive; store the local alias in the private file mail-recipient. The first successful observation per source seeds the baseline. A prior state.json placed in the JobSpy application-support folder is imported on the next mail cycle. Its hash is recorded only after a successful import. Known postings retain their current fingerprints. Outbox records and processed email identities are durable in producer.sqlite. Delivery failures retry on the next cycle. Keep this database and the snapshots together when migrating.

## Muse cron and recovery

Install feed.py on Muse and set FEED_URL and READ_TOKEN in the cron environment. Each environment needs its own SQLite file. Below, FEED means `python3 feed.py --db /private/path/inbox.sqlite`. Schedule the OS command `python3 gate.py --db DB --reader READER.json -- /absolute/path/to/muse-wake` every minute. The trigger receives JOBSPY_RUN_OWNER and JOBSPY_INBOX. It must hand them to the corresponding routine through its private interface. A lightweight command timer performs the first two steps below; an unconditional model routine would spend a turn even on an empty inbox. Every minute:

1. Run `FEED poll`. It checkpoints each fetched page together with its inbox entries. Process pending entries even after a temporary HTTP failure, by attempting the next step.
2. Call `FEED begin-run`. A null owner means no dispatch. Pass a returned owner token to the native career run; if dispatch fails conclusively, release it. Refresh with `FEED --owner TOKEN heartbeat` every minute while the routine runs. A crashed run's lease expires after 15 minutes. Before recovering an external send, reconcile the career claim and the employer receipt.
3. Use `FEED --owner TOKEN next` to read one job at a time. Inspect the official posting in Chrome on the paired Mac. Apply the installed career procedure and record its decision durably. Use `FEED --owner TOKEN record SEQ handled JOURNAL_REF` after a durable decision or confirmed submission. For a blockage, first persist the next action and its due time in the career tracker, then `record SEQ deferred TRACKER_REF`. Continue to the next job.
4. Release with `FEED --owner TOKEN end-run` when done. New items arriving during processing remain in the inbox. Keep the existing follow-up and authorization deadlines independently scheduled.

One production career journal must own all submissions, including when different sources identify the same official posting. Any uncertain claimed submission requires reconciliation. The approved application and its CV hash have to match before the real form submission.

## Acceptance and suspension

Run test_flow.py with FEED_TEST_ENV=staging against a fresh isolated Worker database. The localhost-only receipt_fixture.py serves a deliberately closed listing at /jobs/101 and a test-only PDF upload at /jobs/102 on port 37943; it stores the SHA-256 and receipt reference. Only the staging routine may map the synthetic events to these local URLs. Exercise the actual Muse cron and paired Chrome separately, record the run IDs, compare the generated PDF hash to the receipt, then verify that another tick does not submit twice.

Suspend by disabling only the Muse event cron. Preserve producer and consumer databases, claims and receipts. Reconcile uncertain sends before reactivation.
