"""Compare a dashboard employee's records to the original PostgreSQL query.

Run from the project root with python -m validation.check_prompt_projection.
The process compares full strings in memory. Output contains only counts.
"""
import argparse
from collections import Counter
from datetime import date, datetime, time, timezone
import os

import httpx

from hg.source import CST, get_platform, open_source


REFERENCE = r"""
WITH extracted AS MATERIALIZED (
    SELECT e.user_id, e.username_snapshot AS username, e.api_key_name_snapshot AS api_key_name,
           e.created_at,
           NULLIF(BTRIM(SPLIT_PART(e.full_prompt, E'\n\nYou are Codex', 1)), '') AS user_prompt
    FROM public.prompt_audit_events AS e
    WHERE e.username_snapshot = %s AND e.api_key_name_snapshot = %s
      AND e.full_prompt <> '' AND POSITION(E'\n\nYou are Codex' IN e.full_prompt) > 0
      {period_filter}
)
SELECT user_id, username, api_key_name, user_prompt, COUNT(*) AS used_times,
       MIN(created_at) AS first_used, MAX(created_at) AS last_used
FROM extracted
WHERE user_prompt !~* '^(you are|# overview|<in-app-browser-context|## memory writing agent|analyze this rollout|\.inspect|this block is automatically)'
GROUP BY user_id, username, api_key_name, user_prompt
ORDER BY last_used DESC
"""


def timestamp(value):
    instant = datetime.fromisoformat(value) if isinstance(value, str) else value
    return instant.astimezone(timezone.utc)


def signature(row):
    return (row["user_id"], row["username"], row["api_key_name"], row["user_prompt"],
            row["used_times"], timestamp(row["first_used"]), timestamp(row["last_used"]))


def check(client, pg, options, scope):
    params = [options.username, options.key]
    clause = ""
    query = dict(scope=scope, period="month", start_day=options.month, limit=17)
    if scope == "period":
        first = date.fromisoformat(options.month).replace(day=1)
        end = date(first.year + (first.month == 12), first.month % 12 + 1, 1)
        params.extend(datetime.combine(day, time.min, CST) for day in (first, end))
        clause = "AND e.created_at >= %s AND e.created_at < %s"
    expected = pg.execute(REFERENCE.format(period_filter=clause), params).fetchall()
    seen = []
    offset = 0
    while True:
        response = client.get(f"/api/activity/{options.employee}/prompts", params={**query, "offset": offset})
        response.raise_for_status()
        page = response.json()
        seen.extend(page["rows"])
        offset += len(page["rows"])
        if offset >= page["total"]:
            break
        if not page["rows"]:
            raise RuntimeError("Pagination ended before total")
    records = [r for r in seen if (r["platform_id"], r["username"], r["api_key_name"]) ==
               (options.platform, options.username, options.key)]
    source = Counter(signature(r) for r in expected)
    actual = Counter(signature(r) for r in records)
    last_times = [timestamp(r["last_used"]) for r in seen]
    ordered = last_times == sorted(last_times, reverse=True)
    missing, extra = sum((source - actual).values()), sum((actual - source).values())
    print(f"{scope} groups={len(expected)} events={sum(r['used_times'] for r in expected)} "
          f"api_groups={len(records)} missing={missing} extra={extra} latest_first={ordered}")
    return ordered and missing == extra == 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("platform", "username", "key", "employee", "month"):
        parser.add_argument("--" + name, required=True)
    options = parser.parse_args()
    # Admin credentials are only sent to the local test service.
    with httpx.Client(base_url="http://127.0.0.1:60287", timeout=60, trust_env=False) as client:
        client.post("/api/login", json=dict(username=os.getenv("HG_ADMIN_USERNAME", "admin"),
                    password=os.environ["HG_ADMIN_PASSWORD"])).raise_for_status()
        with open_source(get_platform(options.platform)) as pg:
            results = [check(client, pg, options, scope) for scope in ("all", "period")]
        client.post("/api/logout").raise_for_status()
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
