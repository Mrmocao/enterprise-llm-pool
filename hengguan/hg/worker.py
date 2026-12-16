"""Run the independently restartable collection, aggregation and operations worker."""
import argparse
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta
from hashlib import sha256

import sqlalchemy as sa

from .auth import cleanup_expired_auth
from .db import engine
from .account_pool import refresh as refresh_account_pool
from .main import migrate
from .ops import run_periodic
from .period_audit import run_scheduled
from .rollup import rebuild
from .daily import rebuild as rebuild_daily
from .prompt_daily import rebuild as rebuild_prompts
from .source import collect, CST, list_platforms, reconcile, source_days, SourceError

log = logging.getLogger("hengguan.worker")


@contextmanager
def maintenance_slot(pid):
    """A live backfill holds this lock across day boundaries. MySQL drops it on disconnect."""
    with engine.connect() as conn:
        if conn.dialect.name != "mysql":
            yield True
            return
        name = "hg-source-" + sha256((conn.engine.url.database + ":" + pid).encode()).hexdigest()[:48]
        acquired = bool(conn.scalar(sa.text("SELECT GET_LOCK(:name, 0)"), {"name": name}))
        try:
            yield acquired
        finally:
            if acquired:
                conn.execute(sa.text("SELECT RELEASE_LOCK(:name)"), {"name": name})


def daily_check(pid, day):
    result = reconcile(pid, day)
    covered = result["audit_events"] is None or result["audit_events"] == result["local_events"]
    if result["matched"] and covered:
        return
    result = collect(pid, day=day)["reconciliation"]
    if not result["matched"] or (result["audit_events"] is not None and result["audit_events"] != result["local_events"]):
        log.warning("平台 %s 在 %s 重放后仍有差异，请检查源端保留策略及对账记录", pid, day)


def refresh_source(pid, today, last_day, last_review):
    yesterday = today - timedelta(days=1)
    with maintenance_slot(pid) as acquired:
        if not acquired:
            return
        if last_day.get(pid) != today:
            daily_check(pid, yesterday)
            last_day[pid] = today
        collect(pid, batch_size=5000, max_batches=12)
        current_clock = time.monotonic()
        if pid in last_review and current_clock - last_review[pid] < 900:
            return
        last_review[pid] = current_clock
        with engine.connect() as conn:
            oldest = conn.scalar(sa.select(source_days.c.day).where(source_days.c.platform_id == pid,
                source_days.c.day < yesterday).order_by(source_days.c.checked_at, source_days.c.day).limit(1))
        if oldest:
            daily_check(pid, oldest)


def run(once=False):
    from .db import setup_mode
    if setup_mode:
        log.info("等待网页配置中控台 MySQL 并重启服务")
        while not once:
            time.sleep(60)
        return
    migrate()
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="summaries") as pool:
        collection_loop(once, pool)


def collection_loop(once, pool):
    summary = None
    last_day = {}
    last_review = {}
    last_inventory = {}
    last_ops = None
    while True:
        for platform in list_platforms():
            if not platform["enabled"]:
                continue
            pid = platform["id"]
            clock = time.monotonic()
            if pid not in last_inventory or clock-last_inventory[pid] >= 300:
                try:
                    refresh_account_pool(pid)
                    last_inventory[pid] = clock
                except Exception:
                    log.exception("平台 %s 接入账号快照更新失败", pid)
            try:
                refresh_source(pid, datetime.now(CST).date(), last_day, last_review)
            except SourceError as exc:
                log.info("平台 %s 采集结果 %s", pid, exc)
            except Exception:
                log.exception("平台 %s 采集异常", pid)
        try:
            rebuild(8)
        except Exception:
            log.exception("小时汇总失败，将在下一轮重试")
        try:
            rebuild_daily(engine, limit=60, time_budget=20)
        except Exception:
            log.exception("按日汇总失败，将在下一轮重试")
        try:
            rebuild_prompts(engine)
        except Exception:
            log.exception("提问按日汇总失败，将在下一轮重试")
        if last_ops is None or time.monotonic() - last_ops >= 900:
            try:
                run_periodic()
            except Exception:
                log.exception("异常计算或通知投递失败")
            try:
                cleanup_expired_auth()
            except Exception:
                log.exception("过期登录记录清理失败")
            last_ops = time.monotonic()
        if summary is None or summary.done():
            if summary is not None:
                try:
                    summary.result()
                except Exception:
                    log.exception("周期总结调度失败，将在下一轮重试")
            summary = pool.submit(run_scheduled)
        if once:
            summary.result()
            return
        time.sleep(60)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    logging.basicConfig(level=logging.INFO)
    run(parser.parse_args().once)
