"""SQL extraction cursor, encrypted round trip, exact digest and namespace boundaries."""
from datetime import datetime, timezone
import hashlib

import pytest
import sqlalchemy as sa

from hg import prompt_extract as extract, source, prompt_results
from hg.identity import bindings, employees


class Results(list):
    def fetchone(self):
        return self[0]


class Pg:
    def __init__(self):
        self.when=datetime(2026,11,19,0,0,0,191919,tzinfo=timezone.utc)
        self.text=" 这个问题  保留\t空白\n"
        self.crash=True

    def execute(self, query, params):
        if "max(id) AS last_id" in query:
            ids=[n for n in (1,2,3) if n>params["after"]][:params["n"]]
            return Results([dict(last_id=max(ids,default=None),water=self.when,scanned=len(ids))])
        assert "NULLIF(BTRIM(SPLIT_PART" in query and "user_prompt !~*" in query
        assert params["sep"] == "\n\nYou are Codex"
        if params["selected_users"]:
            assert params["selected_keys"]==["测试昵称"] and "AND EXISTS" in query
        else:
            assert "AND EXISTS" not in query
        n=params["until"]
        if self.crash and n==2:
            raise RuntimeError("interrupted")
        if n==2:
            return []
        return Results([dict(source_id=n,user_id=7,key_id=8,username="测试用户",api_key_name="测试昵称",
            model="gpt-test",at=self.when,text=self.text)])


def test_encrypted_extraction_and_resume(monkeypatch,tmp_path):
    engine=sa.create_engine("sqlite:///"+str(tmp_path/"test.db"))
    monkeypatch.setattr(source,"engine",engine)
    source.metadata.create_all(engine)
    schema={"prompt_audit_events":{**dict.fromkeys(extract.REQUIRED,"text"),"model":"text"}}
    pg=Pg()
    pid=source.save_platform(dict(id="dev",name="test",enabled=True))
    with engine.begin() as conn:
        conn.execute(employees.insert().values(emp_no="T-01",name="测试",studio="组"))
        conn.execute(bindings.insert().values(platform_id=pid,kind="key",source_id=8,emp_no="T-01"))
        conn.execute(extract.targets.insert().values(platform_id=pid,selector="chosen",
            username="测试用户",api_key_name="测试昵称"))
    _, token=source.acquire(pid)
    try:
        with pytest.raises(RuntimeError,match="interrupted"):
            extract.ingest(pg,pid,token,schema,batch_size=1)
        with engine.connect() as c:
            assert source.stream_state(c,pid,extract.STREAM)["cursor"]==1
            cipher=c.scalar(sa.text("SELECT text FROM hg_sql_prompts"))
            assert cipher.startswith("gAAAA") and pg.text not in cipher
            row=c.execute(sa.select(extract.sql_prompts)).mappings().one()
            assert row["text"]==pg.text
            assert row["model"]=="gpt-test"
            assert row["digest"]==hashlib.sha256(pg.text.encode("utf8")).hexdigest()
            assert row["at"].microsecond==191919
        pg.crash=False
        result=extract.ingest(pg,pid,token,schema,batch_size=1)
        assert result["scanned"]==2 and result["matched"]==1 and result["cursor"]==3
        assert extract.ingest(pg,pid,token,schema)["scanned"]==0
        with engine.begin() as c:
            assert list(c.scalars(sa.select(extract.sql_prompts.c.source_id).order_by(extract.sql_prompts.c.source_id)))==[1,3]
            c.execute(extract.targets.delete())
            c.execute(bindings.delete())
        assert extract.ingest(pg,pid,token,schema,batch_size=1)["matched"]==2
        with engine.connect() as c:
            assert source.stream_state(c,pid,extract.STREAM)["status"]=="idle"
            assert c.scalar(sa.select(prompt_results.results.c.repeat_count))==2
    finally:
        engine.dispose()
