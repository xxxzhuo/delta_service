from __future__ import annotations

import sqlite3

from tools.split_jdy_reference_db import split_database


def test_split_database_writes_raw_logical_and_snapshot_files(tmp_path) -> None:
    source = tmp_path / 'jdy-reference.db'
    with sqlite3.connect(source) as conn:
        conn.execute('create table jdy_raw_records (id integer primary key, run_id text, payload_json text)')
        conn.execute('create table jdy_logical_records (id integer primary key, run_id text, payload_json text)')
        conn.execute('create table jdy_reference_snapshots (id integer primary key, run_id text, snapshot_json text)')
        conn.execute('create table jdy_sync_runs (id integer primary key, status text)')
        conn.execute("insert into jdy_raw_records (run_id, payload_json) values ('r1', '{}')")
        conn.execute("insert into jdy_logical_records (run_id, payload_json) values ('r1', '{}')")
        conn.execute("insert into jdy_reference_snapshots (run_id, snapshot_json) values ('r1', '{}')")
        conn.execute("insert into jdy_sync_runs (status) values ('success')")

    manifest = split_database(source, tmp_path / 'split')

    assert set(manifest['groups']) == {'raw', 'logical', 'snapshot'}
    assert manifest['groups']['raw']['tables']['jdy_raw_records'] == 1
    assert manifest['groups']['logical']['tables']['jdy_logical_records'] == 1
    assert manifest['groups']['snapshot']['tables']['jdy_reference_snapshots'] == 1
    for group_name in ('raw', 'logical', 'snapshot'):
        db_path = tmp_path / 'split' / f'{group_name}.db'
        assert db_path.exists()
        with sqlite3.connect(db_path) as conn:
            assert conn.execute('select count(*) from jdy_sync_runs').fetchone()[0] == 1
