"""Swappable retriever: FTS5 (keyword) + local embeddings (numpy), fused with RRF, plus a time-overlap boost."""
from __future__ import annotations

from datetime import date

from . import dates as D
from .util import content_words


class Retriever:
    """Interface: replace HybridRetriever with anything exposing search()."""

    def search(self, query: str, *, k: int = 8, time_range: tuple[date, date] | None = None,
               include_noise: bool = False, include_stale: bool = False) -> list[dict]:
        raise NotImplementedError


class HybridRetriever(Retriever):
    def __init__(self, core, w_fts: float = 1.0, w_vec: float = 1.0, time_bonus: float = 0.012) -> None:
        self.core, self.w_fts, self.w_vec, self.time_bonus = core, w_fts, w_vec, time_bonus
        self._qv: dict = {}

    def _allowed(self, include_noise: bool, include_stale: bool) -> set[int]:
        q = "SELECT id FROM chunks WHERE 1=1"
        if not include_noise:
            q += " AND noise=0"
        if not include_stale:
            q += " AND stale=0"
        return {r["id"] for r in self.core.conn.execute(q)}

    def search(self, query, *, k=8, time_range=None, include_noise=False, include_stale=False):
        core = self.core
        allowed = self._allowed(include_noise, include_stale)
        if not allowed:
            return []
        score: dict[int, float] = {}
        fts_hit: set[int] = set()
        toks = list(dict.fromkeys(content_words(query)))[:20]
        if toks:
            q = " OR ".join('"' + t.replace('"', "") + '"' for t in toks)
            try:
                rows = core.conn.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY bm25(chunks_fts, 1.0, 0.7) LIMIT 40", (q,)).fetchall()
            except Exception:
                rows = []
            rank = 0
            for r in rows:
                if r[0] in allowed:
                    score[r[0]] = score.get(r[0], 0) + self.w_fts / (60 + rank)
                    fts_hit.add(r[0])
                    rank += 1
        sims: dict[int, float] = {}
        if core.chunk_idx.ids:
            key = query[:800]
            qv = self._qv.get(key)
            if qv is None:
                qv = self._qv[key] = core.embedder.encode([key], query=True)[0]
            for rank, (cid, sim) in enumerate(core.chunk_idx.search(qv, 40, allowed)):
                sims[cid] = sim
                score[cid] = score.get(cid, 0) + self.w_vec / (60 + rank)
        out = []
        for cid, sc in score.items():
            r = core.conn.execute("SELECT c.*, m.ts AS ts FROM chunks c JOIN messages m ON m.id=c.msg_id WHERE c.id=?", (cid,)).fetchone()
            if not r:
                continue
            bonus = 0.0
            if time_range:
                ds, de = D.to_date(r["date_start"]), D.to_date(r["date_end"])
                md = D.to_date(r["ts"])
                if (ds and de and ds <= time_range[1] and de >= time_range[0]) or (md and time_range[0] <= md <= time_range[1]):
                    bonus = self.time_bonus
            out.append({"chunk_id": cid, "msg_id": r["msg_id"], "text": r["text"], "facts_text": r["facts_text"], "date_start": r["date_start"],
                        "date_end": r["date_end"], "trust": r["trust"], "stale": r["stale"], "noise": r["noise"], "ts": r["ts"],
                        "score": (sc + bonus) * (r["weight"] if r["weight"] is not None else 1.0), "confidential": r["confidential"], "sim": sims.get(cid, 0.0), "fts": cid in fts_hit})
        out.sort(key=lambda x: -x["score"])
        picked, per_msg = [], {}
        for h in out:
            if per_msg.get(h["msg_id"], 0) >= 2:
                continue
            per_msg[h["msg_id"]] = per_msg.get(h["msg_id"], 0) + 1
            picked.append(h)
            if len(picked) >= k:
                break
        return picked
