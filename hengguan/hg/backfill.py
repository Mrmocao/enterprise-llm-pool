"""Backfill complete Beijing dates and bootstrap incremental cursors after verification.

Run with python -m hg.backfill PLATFORM [--priority-month YYYY-MM]. A restart
skips matched closed days. The open day is replayed against a fresh snapshot.
"""
import argparse
from datetime import date, timedelta
from time import monotonic, sleep

import sqlalchemy as sa

from . import source as s


def snapshot(pid):
    with s.open_source(s.get_platform(pid)) as pg:
        schema = s.inspect_source(pg)
        streams = [("usage", "usage_logs")]
        if s.audit_select(schema):
            streams.append(("audit", "prompt_audit_events"))
        anchors = {}
        for stream, table in streams:
            anchor = pg.execute(
                f"SELECT min(created_at) AS start, max(created_at) AS end, max(id) AS id FROM public.{table}"
            ).fetchone()
            if anchor["id"] is not None:
                anchors[stream] = anchor
        return anchors


def settled_days(pid):
    with s.engine.connect() as conn:
        rows = conn.execute(sa.select(s.source_days).where(s.source_days.c.platform_id == pid)).mappings()
        return {
            row["day"] for row in rows
            if row["matched"] and (row["audit_events"] is None or row["audit_events"] == row["local_events"])
            and row["checked_at"].replace(tzinfo=s.UTC).astimezone(s.CST).date() > row["day"]
        }


def promote(pid, anchors):
    # All dates through the captured high-water marks have been reconciled.
    _, token = s.acquire(pid)
    try:
        with s.engine.begin() as conn:
            s.heartbeat(conn, pid, token)
            for stream, anchor in anchors.items():
                state = s.stream_state(conn, pid, stream)
                if state["cursor"] <= anchor["id"]:
                    state.update(cursor=anchor["id"], watermark=anchor["end"].replace(tzinfo=None),
                                 status="idle", error=None, updated_at=s.now())
                    s.upsert(conn, s.progress, [state])
    finally:
        with s.engine.begin() as conn:
            conn.execute(s.platforms.update().where(s.platforms.c.id == pid,
                         s.platforms.c.lease_token == token).values(lease_token=None, lease_until=None))


def backfill(pid, priority_month=None):
    from .worker import maintenance_slot
    with maintenance_slot(pid) as acquired:
        if not acquired:
            raise s.SourceError("平台正在执行采集任务，请在本批结束后启动回补", 409)
        _fill_days(pid, priority_month)


def _fill_days(pid, priority_month):
    anchors = snapshot(pid)
    if not anchors:
        print("来源尚无事实", flush=True)
        return
    start = min(a["start"] for a in anchors.values()).astimezone(s.CST).date()
    end = max(a["end"] for a in anchors.values()).astimezone(s.CST).date()
    dates = [start + timedelta(days=n) for n in range((end-start).days+1)]
    done = settled_days(pid)
    dates.sort(key=lambda d: (priority_month is not None and d.strftime("%Y-%m") != priority_month, d))
    for day in dates:
        if day in done:
            continue
        since = monotonic()
        for attempt in range(7):
            try:
                result = s.collect(pid, day, batch_size=8000)
                rec = result["reconciliation"]
                if not rec["matched"] or (rec["audit_events"] is not None and rec["audit_events"] != rec["local_events"]):
                    raise s.SourceError(f"{day} 源端对账仍有差异", 409)
                break
            except s.SourceError as exc:
                if attempt == 6 or not s.get_platform(pid)["enabled"]:
                    raise
                print(f"{day} 重试 {attempt+1}，{exc}",flush=True)
                sleep(min(30,2**attempt))
        print(f"{day} requests={result['usage']} audit={result['audit']} seconds={monotonic()-since:.1f}",flush=True)
    promote(pid, anchors)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("platform_id")
    parser.add_argument("--priority-month")
    args = parser.parse_args()
    backfill(args.platform_id, args.priority_month)
