"""Materialized deduplicated questions in the application database.

Keep key IDs separate in storage so changing an employee binding never requires
rewriting history. The browser combines identical identities owned by one person.
"""
import hashlib
import json
import sqlalchemy as sa

from .db import metadata
from .prompt_extract import sql_prompts as p, EncryptedPrompt

results = sa.Table("hg_audit_prompt_results", metadata,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("identity_hash", sa.String(64), nullable=False),
    sa.Column("platform_id", sa.String(64), nullable=False),
    sa.Column("user_id", sa.BigInteger), sa.Column("key_id", sa.BigInteger),
    sa.Column("username", sa.String(255)), sa.Column("api_key_name", sa.String(255)),
    sa.Column("digest", sa.String(64), nullable=False),
    sa.Column("first_at", p.c.at.type, nullable=False), sa.Column("last_at", p.c.at.type, nullable=False),
    sa.Column("repeat_count", sa.BigInteger, nullable=False),
    sa.Column("text", EncryptedPrompt(), nullable=False),
    sa.Index("ix_hgapr_digest", "platform_id", "digest"),
    sa.Index("ix_hgapr_identity", "identity_hash"),
    sa.Index("ix_hgapr_last", "last_at"))


def hashed(fields):
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False).encode()).hexdigest()


def rebuild(c, pid, digests):
    # Recalculate both the old and new identities on replay, including deletions.
    digests = sorted(set(digests))
    for start in range(0, len(digests), 80):
        batch = digests[start:start+80]
        c.execute(results.delete().where(results.c.platform_id == pid, results.c.digest.in_(batch)))
        cols = [p.c.user_id, p.c.key_id, p.c.username, p.c.api_key_name, p.c.digest, p.c.at, p.c.source_id]
        groups = {}
        for row in c.execute(sa.select(*cols).where(p.c.platform_id == pid, p.c.digest.in_(batch))):
            key = (row.user_id, row.key_id, row.username, row.api_key_name, row.digest)
            if key not in groups:
                identity = hashed([pid, row.user_id, row.username, row.api_key_name, row.digest])
                groups[key] = dict(id=hashed([identity,row.key_id]), identity_hash=identity,
                    platform_id=pid, user_id=row.user_id, key_id=row.key_id, username=row.username,
                    api_key_name=row.api_key_name, digest=row.digest, first_at=row.at, last_at=row.at,
                    repeat_count=0, sample=row.source_id)
            g = groups[key]
            g["repeat_count"] += 1
            g["first_at"] = min(g["first_at"], row.at)
            g["last_at"] = max(g["last_at"], row.at)
        # Copy ciphertext within MySQL. No bulk decryption or plaintext staging.
        for group in groups.values():
            sample = group.pop("sample")
            columns = [sa.literal(value, type_=results.c[k].type) for k,value in group.items()]
            src = sa.select(*columns, p.c.text).where(p.c.platform_id == pid, p.c.source_id == sample)
            c.execute(results.insert().from_select([*group,"text"], src))


def backfill_local(c):
    for pid in c.scalars(sa.select(p.c.platform_id).distinct()).all():
        digests = c.scalars(sa.select(p.c.digest).where(p.c.platform_id == pid).distinct()).all()
        rebuild(c, pid, digests)
