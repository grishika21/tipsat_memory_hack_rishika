"""SQLite store (FTS5 for keyword search). reset() deletes the file and recreates every table."""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.environ.get("MEMORY_DB", ROOT / ".memstore" / "memory.db"))

SCHEMA = """
CREATE TABLE messages(
  id TEXT PRIMARY KEY, seq INTEGER, ts TEXT, type TEXT, source TEXT, op TEXT,
  trust TEXT, text TEXT, raw_json TEXT, one_line TEXT,
  noise INTEGER DEFAULT 0, injection INTEGER DEFAULT 0, forgotten INTEGER DEFAULT 0, processed INTEGER DEFAULT 0);

CREATE TABLE chunks(
  id INTEGER PRIMARY KEY AUTOINCREMENT, msg_id TEXT, idx INTEGER, text TEXT, facts_text TEXT DEFAULT '',
  date_start TEXT, date_end TEXT, state_ref TEXT, trust TEXT, noise INTEGER DEFAULT 0, stale INTEGER DEFAULT 0, emb BLOB,
  weight REAL DEFAULT 1.0, confidential INTEGER DEFAULT 0);
CREATE INDEX chunks_msg ON chunks(msg_id);
CREATE VIRTUAL TABLE chunks_fts USING fts5(text, facts_text, tokenize='porter unicode61 remove_diacritics 2');

CREATE TABLE facts(
  id INTEGER PRIMARY KEY AUTOINCREMENT, subject TEXT, attribute TEXT, value TEXT, owner TEXT, kind TEXT,
  status TEXT DEFAULT 'current', close_reason TEXT, quote TEXT, qualifier TEXT,
  valid_from TEXT, valid_to TEXT, event_date TEXT, event_date_end TEXT,
  confidence REAL, importance INTEGER, trust TEXT, src_msg TEXT, created_ts TEXT, superseded_by INTEGER, routine_of INTEGER,
  confidential INTEGER DEFAULT 0, conf_terms TEXT, source_label TEXT);
CREATE VIRTUAL TABLE facts_fts USING fts5(subject, attribute, value, quote, tokenize='porter unicode61 remove_diacritics 2');

CREATE TABLE episodes(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, date_start TEXT, date_end TEXT, actor TEXT, kind TEXT, text TEXT, quote TEXT,
  trust TEXT, src_msg TEXT, count_key TEXT, related_fact INTEGER, state_ref TEXT, confidential INTEGER DEFAULT 0);

CREATE TABLE rules(
  id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT, scope TEXT, quote TEXT, src_msg TEXT,
  trust TEXT CHECK(trust='high'), valid_from TEXT, valid_to TEXT, active INTEGER DEFAULT 1, rule_json TEXT);

CREATE TABLE meetings(key TEXT PRIMARY KEY, data TEXT, status TEXT, first_msg TEXT, last_msg TEXT, updated_ts TEXT);
CREATE TABLE tasks(key TEXT PRIMARY KEY, data TEXT, status TEXT, first_msg TEXT, last_msg TEXT, updated_ts TEXT);
CREATE TABLE reminders(key TEXT PRIMARY KEY, data TEXT, status TEXT, first_msg TEXT, last_msg TEXT, updated_ts TEXT);
CREATE TABLE emails(key TEXT PRIMARY KEY, data TEXT, status TEXT, first_msg TEXT, last_msg TEXT, updated_ts TEXT);
CREATE TABLE docs(key TEXT PRIMARY KEY, data TEXT, status TEXT, first_msg TEXT, last_msg TEXT, updated_ts TEXT);
CREATE TABLE people(key TEXT PRIMARY KEY, data TEXT, status TEXT, first_msg TEXT, last_msg TEXT, updated_ts TEXT);
CREATE TABLE slack(key TEXT PRIMARY KEY, data TEXT, status TEXT, first_msg TEXT, last_msg TEXT, updated_ts TEXT);
CREATE TABLE state_history(tbl TEXT, key TEXT, msg_id TEXT, ts TEXT, before_json TEXT, after_json TEXT);

CREATE TABLE provenance(derived_table TEXT, derived_id TEXT, src_msg TEXT);
CREATE INDEX prov_src ON provenance(src_msg);
CREATE INDEX prov_der ON provenance(derived_table, derived_id);

CREATE TABLE forget_log(id INTEGER PRIMARY KEY AUTOINCREMENT, term TEXT, norm TEXT, request_msg TEXT, ts TEXT,
  targets TEXT, residue TEXT);

CREATE TABLE forget_lifts(id INTEGER PRIMARY KEY AUTOINCREMENT, term TEXT, msg_id TEXT, ts TEXT);

CREATE TABLE views(name TEXT PRIMARY KEY, json TEXT, built_at TEXT);
CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT);
"""

STATE_TABLES = ("meetings", "tasks", "reminders", "emails", "docs", "people", "slack")


def open_db(fresh: bool = False) -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    if fresh:
        for suffix in ("", "-wal", "-shm", "-journal"):
            try:
                os.remove(str(DB_PATH) + suffix)
            except FileNotFoundError:
                pass
    new = not DB_PATH.exists()
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    if new:
        conn.executescript(SCHEMA)
    else:   # migration: databases made before structured rules lack rules.rule_json
        cols = {r[1] for r in conn.execute("PRAGMA table_info(rules)")}
        if cols and "rule_json" not in cols:
            conn.execute("ALTER TABLE rules ADD COLUMN rule_json TEXT")
    return conn
