"""Your memory system. memory.py stays the thin class the server loads; the logic lives in memory_core/.

The server loads this class and calls these four methods. Keep the signatures; everything
inside is yours. Any storage, any retrieval, any structure.

Every LLM call must go through the helper below, which uses OPENAI_BASE_URL /
OPENAI_API_KEY / MODEL from the environment. At evaluation those point at our proxy, which
allows one model, 8,000 input tokens per call, and a budget per message, question and job
(RULES.md section 5).
"""
from __future__ import annotations

import json
import os
import traceback
import urllib.request

BASE_URL = os.environ.get("OPENAI_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
API_KEY = os.environ.get("OPENAI_API_KEY", "")
MODEL = os.environ.get("MODEL", "deepseek/deepseek-v4.1-flash")

# IMPORTANT - the allowed model is a reasoning model. If you call it with a small
# max_tokens it will spend the whole budget on reasoning and return EMPTY content.
# Our proxy sets reasoning effort to "none" for you, so through OPENAI_BASE_URL you get
# normal replies at any max_tokens. If you ever call OpenRouter directly in development,
# either pass reasoning={"effort": "none"} yourself or allow 1500+ max_tokens.



def llm(messages, max_tokens: int = 500, temperature: float = 0.2) -> str:
    """One chat completion through the allowed model. Do not call any other provider."""
    req = urllib.request.Request(
        f"{BASE_URL}/chat/completions",
        data=json.dumps({"model": MODEL, "messages": messages,
                         "max_tokens": max_tokens, "temperature": temperature}).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {API_KEY}"},
        method="POST")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())["choices"][0]["message"]["content"] or ""


class MemorySystem:
    def __init__(self) -> None:
        # The process is reused across a whole run; the SQLite file and indexes live in memory_core.
        self.core = None
        self._init_error = None
        try:
            from memory_core.core import Core
            self.core = Core()
        except Exception as e:  # never crash the server on start-up
            self._init_error = f"{type(e).__name__}: {e}"
            traceback.print_exc()

    def reset(self) -> None:
        """Wipe everything. Called once before a run starts."""
        try:
            if self.core is None:
                from memory_core.core import Core
                self.core = Core()
            with self.core.lock:
                self.core.reset()
        except Exception:
            traceback.print_exc()

    def add_message(self, message: dict) -> None:
        """ONE message arrives. The raw message is saved first; everything after that is best effort."""
        if self.core is None:
            return
        with self.core.lock:
            try:
                from memory_core import chat, events
                if message.get("type") == "chat":
                    chat.ingest(self.core, message)
                else:
                    from memory_core import trust, views
                    self.core.save_raw(message, trust=trust.origin_trust(message), text=json.dumps(message.get("data", {}), ensure_ascii=False),
                                       one_line=str(message.get("op", "")))
                    events.apply(self.core, message)
                    try:   # facts carried by app messages (one call, only when worth it); a failure never loses the state update
                        chat.extract_event(self.core, message)
                    except Exception:
                        traceback.print_exc()
                    views.rebuild(self.core)
                    self.core.mark_processed(message.get("id"))
            except Exception:
                traceback.print_exc()
                try:  # a failure must never lose the raw message
                    if not self.core.conn.execute("SELECT 1 FROM messages WHERE id=?", (message.get("id"),)).fetchone():
                        self.core.save_raw(message, trust="medium", text=json.dumps(message, ensure_ascii=False)[:4000], one_line="(unprocessed)")
                except Exception:
                    traceback.print_exc()

    def answer(self, question: str) -> dict:
        """Answer from memory (at most 2 model calls and 4,000 input tokens)."""
        fallback = {"answer": "I don't know.", "evidence": [], "trace": []}
        if self.core is None:
            return {**fallback, "trace": [f"init failed: {self._init_error}"]}
        with self.core.lock:
            try:
                from memory_core import answer as A
                return A.answer(self.core, question)
            except Exception as e:
                traceback.print_exc()
                return {**fallback, "trace": [f"error: {type(e).__name__}: {e}"]}

    def act(self, request: str, world: dict) -> dict:
        """Carry out a request with the mock world's tools (briefing -> tool loop -> preflight guard). Never raises."""
        if self.core is None:
            return {"reply": "I couldn't start up, so I made no changes.", "trace": [f"init failed: {self._init_error}"]}
        with self.core.lock:
            try:
                from memory_core import act as A
                return A.run(self.core, request, world or {})
            except Exception as e:
                traceback.print_exc()
                return {"reply": "Something went wrong, so I made no changes.", "trace": [f"error: {type(e).__name__}: {e}"]}
