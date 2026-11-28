"""Local embeddings: bge-small-en-v1.5 (ONNX) via onnxruntime + tokenizers + numpy. No torch, no network.
If the model is missing, a hashed bag-of-words embedder keeps the system working (never crash)."""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "
DIM = 384


def _model_dir() -> Path | None:
    for cand in (os.environ.get("EMBED_MODEL_DIR"), "/opt/models/bge-small-en-v1.5", str(ROOT / ".models" / "bge-small-en-v1.5")):
        if cand and (Path(cand) / "onnx" / "model.onnx").exists():
            return Path(cand)
    return None


class Embedder:
    def __init__(self) -> None:
        self.session = None
        self.tok = None
        self.kind = "hash"
        self._load()

    def _load(self) -> None:
        d = _model_dir()
        if d is None:
            return
        try:
            import onnxruntime as ort
            from tokenizers import Tokenizer
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 2
            self.session = ort.InferenceSession(str(d / "onnx" / "model.onnx"), opts, providers=["CPUExecutionProvider"])
            self.tok = Tokenizer.from_file(str(d / "tokenizer.json"))
            self.tok.enable_truncation(max_length=320)
            self.tok.enable_padding()
            self.input_names = {i.name for i in self.session.get_inputs()}
            self.kind = "bge-small-en-v1.5"
        except Exception:
            self.session = None
            self.tok = None
            self.kind = "hash"

    def encode(self, texts: list[str], query: bool = False) -> np.ndarray:
        if not texts:
            return np.zeros((0, DIM), dtype=np.float32)
        if self.session is None:
            return self._hash(texts)
        try:
            out = []
            texts = [(QUERY_PREFIX + t) if query else t for t in texts]
            for i in range(0, len(texts), 16):
                enc = self.tok.encode_batch(texts[i:i + 16])
                ids = np.array([e.ids for e in enc], dtype=np.int64)
                mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
                feeds = {"input_ids": ids, "attention_mask": mask}
                if "token_type_ids" in self.input_names:
                    feeds["token_type_ids"] = np.zeros_like(ids)
                hidden = self.session.run(None, feeds)[0]
                cls = hidden[:, 0, :]
                cls = cls / np.maximum(np.linalg.norm(cls, axis=1, keepdims=True), 1e-9)
                out.append(cls.astype(np.float32))
            return np.vstack(out)
        except Exception:
            return self._hash(texts)

    @staticmethod
    def _hash(texts: list[str]) -> np.ndarray:
        m = np.zeros((len(texts), DIM), dtype=np.float32)
        for r, t in enumerate(texts):
            for w in re.findall(r"[a-z0-9]+", t.lower()):
                h = int(hashlib.md5(w.encode()).hexdigest()[:8], 16)
                m[r, h % DIM] += 1.0 if (h >> 9) & 1 else -1.0
        n = np.maximum(np.linalg.norm(m, axis=1, keepdims=True), 1e-9)
        return m / n


class VectorIndex:
    """ids + a numpy matrix. Rows are removed on forget; rebuild from the DB is supported."""

    def __init__(self) -> None:
        self.ids: list[int] = []
        self.mat = np.zeros((0, DIM), dtype=np.float32)

    def add(self, i: int, vec: np.ndarray) -> None:
        self.ids.append(i)
        self.mat = np.vstack([self.mat, vec.reshape(1, -1)])

    def remove(self, ids) -> None:
        drop = set(ids)
        keep = [k for k, i in enumerate(self.ids) if i not in drop]
        self.ids = [self.ids[k] for k in keep]
        self.mat = self.mat[keep] if keep else np.zeros((0, DIM), dtype=np.float32)

    def replace(self, i: int, vec: np.ndarray) -> None:
        if i in self.ids:
            self.mat[self.ids.index(i)] = vec
        else:
            self.add(i, vec)

    def search(self, qvec: np.ndarray, k: int = 20, allowed: set | None = None) -> list[tuple[int, float]]:
        if not self.ids:
            return []
        sims = self.mat @ qvec.reshape(-1)
        order = np.argsort(-sims)
        out = []
        for j in order:
            if allowed is not None and self.ids[j] not in allowed:
                continue
            out.append((self.ids[j], float(sims[j])))
            if len(out) >= k:
                break
        return out

    def clear(self) -> None:
        self.ids = []
        self.mat = np.zeros((0, DIM), dtype=np.float32)
