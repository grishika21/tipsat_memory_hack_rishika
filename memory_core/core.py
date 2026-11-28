"""Core: owns the SQLite connection, the embedding indexes, and the shared write helpers."""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime

import numpy as np

from . import dates as D
from .db import STATE_TABLES, open_db
from .embed import Embedder, VectorIndex
from .util import clip

MAX_CHUNK_CHARS = 900


class Core:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.embedder = Embedder()
        self.chunk_idx = VectorIndex()
        self.fact_idx = VectorIndex()
        self.conn = None
        self.reset()

    # ------------------------------------------------------------------ lifecycle
    def reset(self) -> None:
        with self.lock:
            if self.conn is not None:
                try:
                    self.conn.close()
                except Exception:
                    pass
            self.conn = open_db(fresh=True)
            D.TZ = D.DEFAULT_TZ
            self.chunk_idx.clear()
            self.fact_idx.clear()
            self._seq = 0

    # ------------------------------------------------------------------ meta
    def meta_get(self, k: str, default=None):
        r = self.conn.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        return r["v"] if r else default

    def meta_set(self, k: str, v: str) -> None:
        self.conn.execute("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))

    def now(self) -> datetime:
        return D.parse_ts(self.meta_get("now", "")) if self.meta_get("now") else datetime.now(D.TZ)

    # ------------------------------------------------------------------ raw messages
    def save_raw(self, msg: dict, *, trust: str, text: str, one_line: str, noise: int = 0, injection: int = 0) -> None:
        """Always the first write, so a later model failure never loses the message."""
        D.set_tz_from_ts(msg.get("ts") or "")
        self._seq += 1
        self.conn.execute(
            "INSERT OR REPLACE INTO messages(id,seq,ts,type,source,op,trust,text,raw_json,one_line,noise,injection,forgotten,processed) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,0,0)",
            (msg.get("id"), self._seq, msg.get("ts"), msg.get("type"), msg.get("source"), msg.get("op"), trust, text,
             json.dumps(msg, ensure_ascii=False), one_line, noise, injection))
        self.meta_set("now", msg.get("ts") or "")

    def mark_processed(self, msg_id: str) -> None:
        self.conn.execute("UPDATE messages SET processed=1 WHERE id=?", (msg_id,))

    def msg_ts(self, msg_id: str) -> str:
        r = self.conn.execute("SELECT ts FROM messages WHERE id=?", (msg_id,)).fetchone()
        return r["ts"] if r else ""

    # ------------------------------------------------------------------ chunks
    @staticmethod
    def split_text(text: str) -> list[str]:
        text = text.strip()
        if len(text) <= MAX_CHUNK_CHARS:
            return [text] if text else []
        parts = re.split(r"(?<=[.!?\n])\s+", text)
        chunks, cur = [], ""
        for p in parts:
            while len(p) > MAX_CHUNK_CHARS:  # a very long unbroken run
                if cur:
                    chunks.append(cur)
                    cur = ""
                chunks.append(p[:MAX_CHUNK_CHARS])
                p = p[MAX_CHUNK_CHARS - 120:]
            if len(cur) + len(p) + 1 > MAX_CHUNK_CHARS and cur:
                chunks.append(cur)
                cur = cur[-120:] + " " + p  # small overlap
            else:
                cur = (cur + " " + p).strip()
        if cur:
            chunks.append(cur)
        return chunks

    def add_chunks(self, msg_id: str, text: str, *, trust: str, ts: str, noise: int = 0, state_ref: str | None = None,
                   date_span: tuple[str | None, str | None] | None = None, weight: float = 1.0) -> list[int]:
        pieces = self.split_text(text)
        ids = []
        ref = D.parse_ts(ts)
        vecs = self.embedder.encode(pieces) if pieces else []
        for i, piece in enumerate(pieces):
            ds, de = D.span_of(piece, ref)
            if date_span and date_span[0]:
                ds = min(x for x in (ds, date_span[0]) if x)
                de = max(x for x in (de, date_span[1] or date_span[0]) if x)
            cur = self.conn.execute(
                "INSERT INTO chunks(msg_id,idx,text,date_start,date_end,state_ref,trust,noise,emb,weight) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (msg_id, i, piece, ds, de, state_ref, trust, noise, vecs[i].tobytes(), weight))
            cid = cur.lastrowid
            self.conn.execute("INSERT INTO chunks_fts(rowid,text,facts_text) VALUES(?,?,?)", (cid, piece, ""))
            self.chunk_idx.add(cid, vecs[i])
            ids.append(cid)
        return ids

    def set_chunk_facts(self, chunk_id: int, facts_text: str) -> None:
        """Fact-augmented key: the chunk is indexed (FTS + embedding) together with the facts extracted from it."""
        r = self.conn.execute("SELECT text FROM chunks WHERE id=?", (chunk_id,)).fetchone()
        if not r:
            return
        self.conn.execute("UPDATE chunks SET facts_text=? WHERE id=?", (facts_text, chunk_id))
        self.conn.execute("DELETE FROM chunks_fts WHERE rowid=?", (chunk_id,))
        self.conn.execute("INSERT INTO chunks_fts(rowid,text,facts_text) VALUES(?,?,?)", (chunk_id, r["text"], facts_text))
        vec = self.embedder.encode([r["text"] + "\n" + facts_text])[0]
        self.conn.execute("UPDATE chunks SET emb=? WHERE id=?", (vec.tobytes(), chunk_id))
        self.chunk_idx.replace(chunk_id, vec)

    def delete_chunks(self, chunk_ids: list[int]) -> None:
        for cid in chunk_ids:
            self.conn.execute("DELETE FROM chunks_fts WHERE rowid=?", (cid,))
            self.conn.execute("DELETE FROM chunks WHERE id=?", (cid,))
        self.chunk_idx.remove(chunk_ids)

    def mark_stale(self, state_ref: str, keep_msg: str | None = None) -> None:
        self.conn.execute("UPDATE chunks SET stale=1 WHERE state_ref=? AND (? IS NULL OR msg_id<>?)", (state_ref, keep_msg, keep_msg))

    # ------------------------------------------------------------------ provenance
    def link(self, table: str, derived_id, src_msg: str) -> None:
        if src_msg:
            self.conn.execute("INSERT INTO provenance(derived_table,derived_id,src_msg) VALUES(?,?,?)", (table, str(derived_id), src_msg))

    # ------------------------------------------------------------------ state store (plain code)
    def state_upsert(self, tbl: str, key: str, patch: dict, msg_id: str, ts: str, *, status: str | None = None) -> tuple[dict, dict]:
        assert tbl in STATE_TABLES
        row = self.conn.execute(f"SELECT * FROM {tbl} WHERE key=?", (key,)).fetchone()
        before = json.loads(row["data"]) if row else {}
        after = {**before, **{k: v for k, v in patch.items() if v is not None}}
        st = status or (row["status"] if row else after.get("status", "open"))
        if row:
            self.conn.execute(f"UPDATE {tbl} SET data=?, status=?, last_msg=?, updated_ts=? WHERE key=?",
                              (json.dumps(after, ensure_ascii=False), st, msg_id, ts, key))
            self.conn.execute("INSERT INTO state_history VALUES(?,?,?,?,?,?)",
                              (tbl, key, msg_id, ts, json.dumps(before, ensure_ascii=False), json.dumps(after, ensure_ascii=False)))
        else:
            self.conn.execute(f"INSERT INTO {tbl}(key,data,status,first_msg,last_msg,updated_ts) VALUES(?,?,?,?,?,?)",
                              (key, json.dumps(after, ensure_ascii=False), st, msg_id, msg_id, ts))
        self.link(tbl, key, msg_id)
        return before, after

    def state_get(self, tbl: str, key: str) -> dict | None:
        row = self.conn.execute(f"SELECT * FROM {tbl} WHERE key=?", (key,)).fetchone()
        return json.loads(row["data"]) if row else None

    # ------------------------------------------------------------------ episodes
    def add_episode(self, *, ts: str, actor: str, kind: str, text: str, src_msg: str, trust: str, quote: str = "",
                    date_start: str | None = None, date_end: str | None = None, count_key: str | None = None,
                    related_fact: int | None = None, state_ref: str | None = None) -> int:
        cur = self.conn.execute(
            "INSERT INTO episodes(ts,date_start,date_end,actor,kind,text,quote,trust,src_msg,count_key,related_fact,state_ref) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (ts, date_start or ts[:10], date_end or date_start or ts[:10], actor, kind, clip(text, 400), clip(quote, 300), trust,
             src_msg, count_key, related_fact, state_ref))
        self.link("episodes", cur.lastrowid, src_msg)
        return cur.lastrowid
