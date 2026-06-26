"""Split the Jiandaoyun reference SQLite database by data temperature.

The production reader still uses the original monolithic database. This script is
the short-term operational step that separates raw records, logical records, and
snapshot metadata into independent SQLite files so their size and lifecycle can
be managed separately before a larger PostgreSQL/ClickHouse migration.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Iterable


TABLE_GROUPS = {
    'raw': ['jdy_raw_records', 'jdy_sync_runs'],
    'logical': ['jdy_logical_records', 'jdy_sync_runs'],
    'snapshot': ['jdy_reference_snapshots', 'jdy_sync_runs'],
}


def _quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute(
        "select 1 from sqlite_master where type='table' and name=?",
        (table,),
    ).fetchone() is not None


def _table_schema(conn: sqlite3.Connection, table: str) -> str:
    row = conn.execute(
        "select sql from sqlite_master where type='table' and name=?",
        (table,),
    ).fetchone()
    if not row or not row[0]:
        raise RuntimeError(f'missing table schema: {table}')
    return str(row[0])


def _copy_table(source: sqlite3.Connection, dest: sqlite3.Connection, table: str, *, batch_size: int = 1000) -> int:
    if not _table_exists(source, table):
        return 0
    dest.execute(_table_schema(source, table))
    columns = [row[1] for row in source.execute(f'pragma table_info({_quote_identifier(table)})')]
    if not columns:
        return 0
    quoted_columns = ','.join(_quote_identifier(column) for column in columns)
    placeholders = ','.join('?' for _ in columns)
    insert_sql = f'insert into {_quote_identifier(table)} ({quoted_columns}) values ({placeholders})'
    select_sql = f'select {quoted_columns} from {_quote_identifier(table)}'
    count = 0
    cursor = source.execute(select_sql)
    while True:
        rows = cursor.fetchmany(batch_size)
        if not rows:
            break
        dest.executemany(insert_sql, rows)
        count += len(rows)
    return count


def split_database(source_path: Path, output_dir: Path, *, force: bool = False) -> dict:
    source_path = source_path.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest: dict = {
        'source': str(source_path),
        'source_size_bytes': source_path.stat().st_size,
        'groups': {},
    }
    with sqlite3.connect(source_path) as source:
        for group_name, tables in TABLE_GROUPS.items():
            output_path = output_dir / f'{group_name}.db'
            if output_path.exists():
                if not force:
                    raise RuntimeError(f'output already exists: {output_path}')
                output_path.unlink()
            table_counts = {}
            with sqlite3.connect(output_path) as dest:
                dest.execute('pragma journal_mode=off')
                dest.execute('pragma synchronous=off')
                for table in tables:
                    table_counts[table] = _copy_table(source, dest, table)
                dest.commit()
                dest.execute('vacuum')
            manifest['groups'][group_name] = {
                'path': str(output_path),
                'size_bytes': output_path.stat().st_size,
                'sha256': _sha256(output_path),
                'tables': table_counts,
            }
    manifest_path = output_dir / 'manifest.json'
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    return manifest


def _parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='Split jdy-reference.db into raw/logical/snapshot SQLite files.')
    parser.add_argument('--source', required=True, help='Path to jdy-reference.db')
    parser.add_argument('--output-dir', required=True, help='Directory for raw.db/logical.db/snapshot.db')
    parser.add_argument('--force', action='store_true', help='Overwrite existing output files')
    return parser.parse_args(argv)


def main(argv: Iterable[str] | None = None) -> None:
    args = _parse_args(argv)
    manifest = split_database(Path(args.source), Path(args.output_dir), force=args.force)
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
