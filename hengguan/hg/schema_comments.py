"""检查或补齐已部署的中控台 MySQL 表和字段注释。"""
import argparse
import re
from contextlib import contextmanager, nullcontext
from hashlib import sha256

from sqlalchemy import text


def missing_comments(conn, table):
    params = {"name": table.name}
    info = conn.execute(text("""
        SELECT TABLE_COMMENT FROM information_schema.TABLES
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :name AND TABLE_TYPE = 'BASE TABLE'
    """), params).first()
    if info is None:
        raise RuntimeError(f"缺少业务表 {table.name}，请先核对应用版本")
    columns = dict(conn.execute(text("""
        SELECT COLUMN_NAME, COLUMN_COMMENT FROM information_schema.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :name
    """), params).tuples().all())
    absent = set(table.c.keys()) - columns.keys()
    if absent:
        raise RuntimeError(f"{table.name} 缺少字段 {', '.join(sorted(absent))}")
    return not info[0], [col for col in table.c if not columns[col.name]]


def column_definitions(ddl, backslash_escapes):
    escape = r"\\[\s\S]|" if backslash_escapes else ""
    tokens = re.compile(rf"'(?:{escape}''|[^'])*'|\"(?:{escape}\"\"|[^\"])*\"|`(?:``|[^`])*`|[(),]")
    depth = 0
    definitions = {}
    for token in tokens.finditer(ddl):
        value = token.group()
        if value == "(":
            if depth == 0:
                start = token.end()
            depth += 1
        elif depth == 1 and value in (",", ")"):
            definition = ddl[start:token.start()].strip()
            match = re.match(r"^`((?:``|[^`])+)`\s", definition)
            if match:
                definitions[match[1].replace("``", "`")] = definition
            if value == ")":
                return definitions
            start = token.end()
        elif value == ")":
            depth -= 1
    raise RuntimeError("无法解析 SHOW CREATE TABLE 返回的字段定义")


def fill_table(conn, table, needs_table, columns, backslash_escapes):
    # MySQL requires the complete column definition when changing its comment.
    quoted = conn.dialect.identifier_preparer.quote_identifier(table.name)
    clauses, params = [], {}
    if needs_table:
        clauses.append("COMMENT = %(table_comment)s")
        params["table_comment"] = table.comment
    if columns:
        ddl = conn.exec_driver_sql(f"SHOW CREATE TABLE {quoted}").one()[1]
        definitions = column_definitions(ddl, backslash_escapes)
        for column in columns:
            key = f"comment_{len(params)}"
            definition = definitions[column.name].replace("%", "%%")
            clauses.append(f"MODIFY COLUMN {definition} COMMENT %({key})s")
            params[key] = column.comment
    clauses.extend(["ALGORITHM=INPLACE", "LOCK=NONE"])
    conn.exec_driver_sql(f"ALTER TABLE {quoted} " + ", ".join(clauses), params)


@contextmanager
def migration_lock(conn, database):
    key = "hg-comments-" + sha256(database.encode()).hexdigest()[:48]
    if not conn.scalar(text("SELECT GET_LOCK(:key, 60)"), {"key": key}):
        raise RuntimeError("其他进程正在补齐数据库注释")
    try:
        previous = conn.exec_driver_sql(
            "SELECT @@SESSION.lock_wait_timeout, @@SESSION.sql_quote_show_create"
        ).one()
        try:
            conn.exec_driver_sql("SET SESSION lock_wait_timeout=5, SESSION sql_quote_show_create=1")
            yield
        finally:
            conn.exec_driver_sql(
                "SET SESSION lock_wait_timeout=%s, SESSION sql_quote_show_create=%s", tuple(previous)
            )
    finally:
        conn.execute(text("SELECT RELEASE_LOCK(:key)"), {"key": key})


def synchronize(conn, metadata, apply=False):
    if conn.dialect.name != "mysql":
        raise RuntimeError("此命令需要连接中控台 MySQL 专库")
    database = conn.exec_driver_sql("SELECT DATABASE()").scalar_one()
    if not database or not database.startswith("hengguan_"):
        raise RuntimeError("请指定 hengguan_ 开头的中控台专库")
    print(f"当前数据库 {database}", flush=True)
    count = 0
    with migration_lock(conn, database) if apply else nullcontext():
        modes = conn.exec_driver_sql("SELECT @@SESSION.sql_mode").scalar_one().split(",")
        for table in metadata.sorted_tables:
            needs_table, columns = missing_comments(conn, table)
            if needs_table or columns:
                names = (["表说明"] if needs_table else []) + [col.name for col in columns]
                print(f"{table.name}  {', '.join(names)}", flush=True)
                count += len(names)
                if apply:
                    fill_table(conn, table, needs_table, columns, "NO_BACKSLASH_ESCAPES" not in modes)
                    if any(missing_comments(conn, table)):
                        raise RuntimeError(f"{table.name} 注释复核失败")
    print(f"{'已补齐' if apply else '待补齐'} {count} 项注释")
    return count


def main():
    from .main import engine, metadata

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="补齐空注释，默认仅检查")
    args = parser.parse_args()
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        synchronize(conn, metadata, args.apply)


if __name__ == "__main__":
    main()
