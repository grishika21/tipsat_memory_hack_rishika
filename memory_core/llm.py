"""Budget-aware Chat Completions client (OPENAI_BASE_URL / OPENAI_API_KEY / MODEL), with tool calling.
Never raises. 413 is reported to the caller (shrink and retry once); 429 is backed off once, then reported."""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request

from .util import approx_tokens

MAX_INPUT = 8000


class Budget:
    def __init__(self, calls: int, tokens: int) -> None:
        self.calls, self.tokens = calls, tokens
        self.used_calls = 0
        self.used_tokens = 0
        self.log: list[dict] = []
        self.last_status = 0

    def left_tokens(self) -> int:
        return self.tokens - self.used_tokens

    def left_calls(self) -> int:
        return self.calls - self.used_calls


def messages_tokens(messages: list[dict], tools: list[dict] | None = None) -> int:
    """Conservative count of everything the model reads: messages, tool calls, tool results and tool schemas."""
    n = 0
    for m in messages:
        n += approx_tokens(str(m.get("content") or "")) + 4
        if m.get("tool_calls"):
            n += approx_tokens(json.dumps(m["tool_calls"], ensure_ascii=False))
        for k in ("name", "tool_call_id"):
            if m.get(k):
                n += approx_tokens(str(m[k]))
    if tools:
        n += approx_tokens(json.dumps(tools, ensure_ascii=False))
    return n


def complete(messages: list[dict], budget: Budget, *, tools: list[dict] | None = None, max_tokens: int = 700,
             timeout: float = 20.0, deadline: float | None = None, retry_transient: bool = True) -> dict | None:
    """One completion. Returns the assistant message dict ({"content","tool_calls"}) or None.
    budget.last_status tells why it failed (413 too big, 429 budget/rate, 0 network, other HTTP code)."""
    est = messages_tokens(messages, tools)
    if est > MAX_INPUT:
        budget.last_status = 413
        budget.log.append({"skipped": "over cap", "est": est})
        return None
    if est > budget.left_tokens() or budget.left_calls() <= 0:
        budget.last_status = 429
        budget.log.append({"skipped": "budget", "est": est})
        return None
    base = os.environ.get("OPENAI_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
    key = os.environ.get("OPENAI_API_KEY", "")
    model = os.environ.get("MODEL", "deepseek/deepseek-v4.1-flash")
    payload = {"model": model, "messages": messages, "max_tokens": max_tokens, "temperature": 0.0,
               "reasoning": {"effort": "none"}}
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    body = json.dumps(payload).encode()
    attempts = 2 if retry_transient else 1
    backed_off = False
    attempt = 0
    while attempt < attempts:
        left = (deadline - time.time()) if deadline else timeout
        if left < 3:
            budget.last_status = budget.last_status or 0
            break
        attempt += 1
        req = urllib.request.Request(f"{base}/chat/completions", data=body, method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
        budget.used_calls += 1
        budget.used_tokens += est
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=min(timeout, left)) as r:
                out = json.loads(r.read())
            msg = out["choices"][0]["message"]
            budget.last_status = 200
            budget.log.append({"ok": True, "est": est, "s": round(time.time() - t0, 2), "tool_calls": len(msg.get("tool_calls") or [])})
            return {"content": msg.get("content") or "", "tool_calls": msg.get("tool_calls") or []}
        except urllib.error.HTTPError as e:
            budget.last_status = e.code
            budget.log.append({"http": e.code, "est": est})
            if e.code in (413, 429):          # rejected before it counted against the window
                budget.used_calls -= 1
                budget.used_tokens -= est
            if e.code == 413:
                return None
            if e.code == 429 and not backed_off:
                backed_off = True
                attempts = max(attempts, 2)
                time.sleep(min(1.5, max(0.0, left - 3)))
                continue
            if e.code < 500 and e.code != 429:
                return None
        except Exception as e:  # timeout / connection reset
            budget.last_status = 0
            budget.log.append({"error": type(e).__name__, "est": est})
        if budget.left_calls() <= 0 or budget.left_tokens() < est:
            break
        time.sleep(0.4)
    return None


def chat(messages: list[dict], budget: Budget, *, max_tokens: int = 700, timeout: float = 20.0,
         retry_transient: bool = True, deadline: float | None = None) -> str | None:
    m = complete(messages, budget, max_tokens=max_tokens, timeout=timeout, deadline=deadline, retry_transient=retry_transient)
    return None if m is None else m["content"]


def parse_json(text: str | None):
    if not text:
        return None
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    m = re.search(r"\{.*\}", text, re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except json.JSONDecodeError:
            return None
    return None
