"""v2.5.0 (regression): added retry logic for upstream timeouts."""
import time

MAX_ATTEMPTS = 3
BACKOFF = 1.0   # production seconds, multiplied by the attempt number


def fetch_with_retry(ctx):
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            return ctx.fetch_upstream()
        except TimeoutError:
            if attempt == MAX_ATTEMPTS:
                return None
            time.sleep(ctx.scaled(BACKOFF * attempt))


def ingest(ctx, item):
    with ctx.db() as conn:                         # connection checked out first...
        conn.execute("insert into items (key, status) values (%s, 'pending')", (item["key"],))
        enrichment = fetch_with_retry(ctx)         # ...and held across every retry
        conn.execute(
            "update items set enrichment = %s, status = 'done' where key = %s",
            (ctx.as_json(enrichment), item["key"]),
        )
    return {"key": item["key"], "enriched": enrichment is not None}
