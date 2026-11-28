"""Tool client for the mock world: schemas and calls over the plain-HTTP interface (tools_url). Never raises."""
from __future__ import annotations

import json
import urllib.error
import urllib.request

WRITE_TOOLS = {"slack_send_message", "slack_schedule_message", "calendar_create_event", "calendar_update_event",
               "calendar_cancel_event", "calendar_respond", "email_send", "email_reply", "docs_comment", "tasks_update",
               "reminders_create", "reminders_complete"}


class ToolClient:
    def __init__(self, tools_url: str, timeout: float = 15.0) -> None:
        self.url = (tools_url or "").rstrip("/")
        self.timeout = timeout
        self._cache: dict[str, tuple[bool, object]] = {}

    def schemas(self, apps: list[str]) -> list[dict]:
        try:
            req = urllib.request.Request(f"{self.url}?apps={','.join(apps)}")
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read()).get("tools", [])
        except Exception:
            return []

    def call(self, name: str, args: dict, cache: bool = False) -> tuple[bool, object]:
        key = name + json.dumps(args, sort_keys=True, ensure_ascii=False)
        if cache and key in self._cache:
            return self._cache[key]
        try:
            req = urllib.request.Request(f"{self.url}/{name}", data=json.dumps(args or {}).encode(), method="POST",
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                out = (True, json.loads(r.read()).get("result"))
        except urllib.error.HTTPError as e:
            try:
                msg = json.loads(e.read()).get("error", f"HTTP {e.code}")
            except Exception:
                msg = f"HTTP {e.code}"
            out = (False, msg)
        except Exception as e:
            out = (False, f"tool call failed: {type(e).__name__}")
        if cache:
            self._cache[key] = out
        return out
