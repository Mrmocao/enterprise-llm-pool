from sqlalchemy.dialects import mysql
from sqlalchemy.schema import CreateTable

from hg.data_dictionary import SCHEMA
from hg.main import metadata
from hg.schema_comments import column_definitions


def test_dictionary_matches_every_application_field_and_mysql_ddl():
    assert set(SCHEMA) == set(metadata.tables)
    for table in metadata.tables.values():
        description, columns = SCHEMA[table.name]
        assert set(columns) == set(table.c.keys())
        ddl = str(CreateTable(table).compile(dialect=mysql.dialect()))
        for comment in [description, *columns.values()]:
            assert any("\u4e00" <= char <= "\u9fff" for char in comment)
            assert comment in ddl


def test_migration_preserves_server_column_definitions():
    definitions = [
        "`id` bigint unsigned NOT NULL AUTO_INCREMENT",
        "`cost` decimal(24,12) NOT NULL DEFAULT '0.000000000000'",
        "`label` varchar(120) COLLATE utf8mb4_bin DEFAULT '内部,(20%)''标签'",
        "`at` datetime(6) DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)",
    ]
    ddl = "CREATE TABLE `t` (" + ",\n".join([*definitions, "PRIMARY KEY (`id`)"]) + ")"
    for backslash_escapes in (True, False):
        assert list(column_definitions(ddl, backslash_escapes).values()) == definitions
