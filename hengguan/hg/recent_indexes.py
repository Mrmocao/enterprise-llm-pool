"""Indexes for precise all-history activity lookups by platform identity."""
import sqlalchemy as sa

from .source import usage, audit_events


def identity_indexes():
    for table, prefix in [(usage,"hgu"),(audit_events,"hga")]:
        for field in ("key_id","user_id"):
            yield sa.Index(f"ix_{prefix}_{field}_at",table.c.platform_id,table.c[field],table.c.at)

indexes = list(identity_indexes())
indexes.append(sa.Index("ix_hga_state_digest",audit_events.c.state,audit_events.c.digest))


def ensure_indexes(conn):
    grouped={}
    for index in indexes:
        grouped.setdefault(index.table,[]).append(index)
    for table,indices in grouped.items():
        previous={i["name"] for i in sa.inspect(conn).get_indexes(table.name)}
        missing=[i for i in indices if i.name not in previous]
        if not missing:
            continue
        if conn.dialect.name=="mysql":
            # Build both secondary indexes in one online scan of each InnoDB table.
            definitions=[f"ADD INDEX {i.name} ({', '.join(c.name for c in i.columns)})" for i in missing]
            conn.exec_driver_sql("ALTER TABLE "+table.name+" "+", ".join(definitions)+", ALGORITHM=INPLACE, LOCK=NONE")
        else:
            for index in missing:
                index.create(conn)
