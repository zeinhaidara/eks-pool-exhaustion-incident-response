"""v2.4.1 (stable): one upstream attempt, no DB connection held while waiting on it."""


def ingest(ctx, item):
    try:
        enrichment = ctx.fetch_upstream()          # no connection held here
    except TimeoutError:
        enrichment = None                          # fail fast, degrade gracefully
    with ctx.db() as conn:                         # connection held only for the write
        conn.execute(
            "insert into items (key, enrichment, status) values (%s, %s, 'done')",
            (item["key"], ctx.as_json(enrichment)),
        )
    return {"key": item["key"], "enriched": enrichment is not None}
