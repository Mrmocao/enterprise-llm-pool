"""Exercise source collection with an isolated application database and a fake read-only source."""
import os
import unittest
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import patch

from cryptography.fernet import Fernet
import sqlalchemy as sa

# Importing source requires an application DSN even when its engine is patched.
os.environ.setdefault("HG_DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("HG_SECRET_KEY", Fernet.generate_key().decode())
from hg import source as s


class SourceRows:
    def __init__(self,rows):
        self.rows=rows
    def fetchall(self):
        return self.rows
    def fetchone(self):
        return self.rows[0]
    def __iter__(self):
        return iter(self.rows)


class FakePG:
    def __init__(self):
        self.fact_rows=[
            dict(source_id=n,user_id=1,key_id=1,at=datetime(2026,9,1,tzinfo=timezone.utc),
                 group_name="G",model="demo",tokens=100*n,cost=Decimal("0.12")*n) for n in (1,2,3)
        ]
        self.audit_rows=[dict(source_id=1,user_id=1,key_id=1,at=self.fact_rows[0]["at"],payload=None)]
        self.fail_at=None

    def execute(self,query,args=()):
        if "information_schema" in query:
            schema={**s.REQUIRED,"prompt_audit_events":s.AUDIT|{"full_prompt"},"prompt_audit_jobs":{"created_at"}}
            return SourceRows([{"table_name":tbl,"column_name":c,"data_type":"text"}
                               for tbl,cols in schema.items() for c in cols])
        if "SELECT id FROM public.users" in query:
            return SourceRows([{"id":1}])
        if "SELECT id,user_id,name FROM public.api_keys" in query:
            return SourceRows([{"id":1,"user_id":1,"name":"经办员模型"}])
        if "coalesce(sum" in query:
            rows=[r for r in self.fact_rows if args[0]<=r["at"]<args[1]]
            return SourceRows([dict(requests=len(rows),tokens=sum(r["tokens"] for r in rows),
                                    cost=sum((r["cost"] for r in rows),Decimal(0)))])
        if "count(*) AS n" in query:
            return SourceRows([{"n":sum(args[0]<=r["at"]<args[1] for r in self.audit_rows)}])
        raise AssertionError(query)

    @contextmanager
    def cursor(self,name,row_factory):
        source=self
        class Cursor:
            def execute(self,query,args):
                rows=source.fact_rows if name=="hg_usage" else source.audit_rows
                assert "full_prompt" not in query
                if "u.id >" in query:
                    rows=[r for r in rows if r["source_id"]>args[0]][:args[1]]
                else:
                    rows=[r for r in rows if args[0]<=r["at"]<args[1]]
                self.rows=list(rows)

            def fetchmany(self,n):
                if source.fail_at and name=="hg_usage" and self.rows and self.rows[0]["source_id"]==source.fail_at:
                    raise RuntimeError("injected disconnect")
                rows,self.rows=self.rows[:n],self.rows[n:]
                return [dict(r) for r in rows]
        yield Cursor()


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.db=sa.create_engine("sqlite:///:memory:")
        s.metadata.create_all(self.db,tables=[s.platforms,s.accounts,s.source_keys,s.usage,s.audit_events,
                                            s.progress,s.day_changes,s.source_days])
        self.engine_patch=patch.object(s,"engine",self.db)
        self.engine_patch.start()
        self.addCleanup(self.engine_patch.stop)
        self.addCleanup(self.db.dispose)
        self.pg=FakePG()
        @contextmanager
        def connect(_platform):
            yield self.pg
        self.source_patch=patch.object(s,"open_source",connect)
        self.source_patch.start()
        self.addCleanup(self.source_patch.stop)
        self.create("a")
        self.create("b")

    def create(self,pid):
        s.save_platform(dict(id=pid,name=pid,host="localhost",port=5432,database="demo",
                             username="reader",password="fake-source-secret"))

    def test_interruption_replay_and_independent_pause(self):
        self.pg.fail_at=2
        with self.assertRaises(s.SourceError):
            s.collect("a",batch_size=1,max_batches=3)
        with self.db.connect() as conn:
            state=s.stream_state(conn,"a","usage")
            self.assertEqual((state["cursor"],state["status"]),(1,"failed"))
        self.pg.fail_at=None
        self.assertEqual(s.collect("a",batch_size=1,max_batches=3)["usage"],2)
        day=date(2026,9,1)
        for _ in range(2):
            rec=s.collect("a",day)["reconciliation"]
            self.assertTrue(rec["matched"])
            self.assertEqual(rec["local"]["tokens"],600)
            self.assertEqual(rec["local_events"],1)
        s.save_platform({"enabled":False},"a")
        with self.assertRaisesRegex(s.SourceError,"暂停"):
            s.collect("a")
        self.assertEqual(s.collect("b",day)["usage"],3)
        self.assertEqual(s.reconcile("a",day)["local"]["requests"],3)
        s.save_platform({"enabled":True},"a")
        self.assertEqual(s.collect("a")["usage"],0)
        with self.db.connect() as conn:
            self.assertEqual(conn.scalar(sa.select(sa.func.count()).select_from(s.usage)),6)
            self.assertEqual(conn.scalar(sa.select(s.audit_events.c.state).limit(1)),"candidate")

    def test_ciphertext_and_readonly_contract(self):
        self.assertEqual(s.key_label(1,"业务项目"),"业务项目")
        self.assertEqual(s.key_label(1,"sk-live1234567890"),"Key #1")
        row=s.get_platform("a")
        self.assertNotIn("fake-source-secret",row["password_enc"])
        self.assertEqual(s.secret_box.decrypt(row["password_enc"].encode()).decode(),"fake-source-secret")
        self.assertNotIn("password_enc",s.list_platforms()[0])
        self.assertNotIn("key", s.accounts.c)
        sql=s.audit_select({"prompt_audit_events": {k:"text" for k in s.AUDIT|{"full_prompt","messages"}}})
        self.assertIn("NULL AS payload",sql)
        self.assertNotIn("full_prompt",sql)
        self.assertNotIn("messages",sql)

    def test_usage_projection_is_compatible_with_latency_field_versions(self):
        current = s.usage_select({**s.REQUIRED, "usage_logs": s.REQUIRED["usage_logs"] | {"duration_ms"}})
        legacy = s.usage_select(s.REQUIRED)
        self.assertIn("u.duration_ms", current)
        self.assertIn("NULL AS duration_ms", legacy)

    def test_expired_and_active_lease(self):
        _,lease=s.acquire("a")
        with self.assertRaisesRegex(s.SourceError,"正在采集"):
            s.acquire("a")
        with self.db.begin() as conn:
            conn.execute(s.platforms.update().where(s.platforms.c.id=="a").values(lease_until=datetime(2000,1,1)))
        _,new_lease=s.acquire("a")
        self.assertNotEqual(new_lease,lease)
        with self.db.begin() as conn:
            with self.assertRaises(s.SourceError):
                s.heartbeat(conn,"a",lease)

if __name__=="__main__":
    unittest.main()
