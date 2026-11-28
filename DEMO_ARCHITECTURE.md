# Demo: architecture and what we built, end to end

*Source of truth: `MEMORY.md` (the participant's design). This page is the walkthrough version for the live demo.*

## One-line pitch
A long-term memory plus an acting agent for a daily-chat assistant. It remembers what matters, lets new facts
supersede old ones without losing history, forgets completely on request, and acts through tools safely, all
inside an 8,000-token-per-call budget with one runtime model (`deepseek/deepseek-v4.1-flash`).

## The big picture

```mermaid
flowchart TB
    subgraph IN[Ingest: POST /message, one message at a time]
        M[Message] --> RAW[(Raw log, saved FIRST)]
        M -->|app event| EV[Event handler: plain code, 0 model calls]
        M -->|user chat| CH[Chat extractor: 1 model call]
        EV --> ST[(State tables: meetings, tasks, reminders, emails, docs, people, Slack)]
        EV --> TL[(Dated timeline)]
        EV -->|noise| N1[One-line record only]
        CH --> TY[Typed items: fact, preference, plan, to-do, hypothetical, completed, cancel, routine, exception, countable, episode, standing instruction]
        TY --> DT[Date resolver in code, +05:30]
        DT --> TR[Trust by origin]
        TR --> SUP[Supersede: close old fact, keep history]
    end

    subgraph STORE[Storage: one SQLite file]
        FA[(facts + FTS5)]
        CK[(chunks + FTS5 + fact-augmented key)]
        EM[(Embeddings: bge-small-en-v1.5 ONNX, numpy)]
        RU[(rules / episodes)]
        PV[(provenance)]
        FL[(forget_log)]
        SUP --> FA
        SUP --> RU
        TY --> CK --> EM
        FA -.-> PV
        CK -.-> PV
        ST --> VW
        FA --> VW[Views rebuilt every time: open loops, person cards, shadow calendar]
    end

    subgraph OUT[Use]
        Q[POST /answer] --> RET[Retriever: FTS5 + cosine, rank-fused + time-overlap boost]
        RET --> CTX[Context packer, ~3,000 tokens, priority order]
        VW --> CTX
        CTX --> ANS[1 model call, must cite item IDs]
        ANS --> FF[Forget-list filter] --> RESP[Answer + real evidence]
        A[POST /act] --> BR[Briefing built in code]
        BR --> LOOP[Tool loop: max 12 calls / 60k tokens / 82 s]
        LOOP --> PF{Preflight guard in code}
        PF -->|ok| W[Mock world tools: Slack, calendar, email, docs, tickets, reminders, contacts]
        PF -->|reject| LOOP
    end

    subgraph DEL[Forget: user says forget X]
        FG[Detect: model + regex fallback] --> CAS[Cascade through provenance: blank raw text, drop chunks and embeddings, remove the SENSITIVE items derived from it]
        CAS --> RB[Rebuild views] --> RES[Automatic residue check across every layer] --> FL
    end
```

## Features to call out in the demo (in order)

### 1. Remember: keep what matters, know who said it
- **Raw log first**: every message saved before any model call, so a failure never loses data.
- **Events with zero model calls**: one record per item, updated as events arrive. A cancelled meeting gets a status instead of being deleted.
- **Noise filter**: notifications, newsletters and chatter get a one-line record only.
- **Chats become typed items** with owner, verbatim quote, source message IDs, `valid_from/valid_to`, confidence, importance.
- **Hypotheticals stay hypothetical** ("maybe") and never become plans. Routines and their exceptions are separate records.
- **Assistant turns are context only**: an item whose quote is not in the user's words is dropped.
- **Trust by origin**: user = high, other people = medium, pasted or automated = low. Low-trust text can be recalled, but can never close a fact, create a rule, or trigger a write. This is the prompt-injection defence.
- **Secrets never kept**: bank/card/ID numbers, passwords and OTPs are matched in code, never stored as facts and scrubbed from indexed text.
- **Dates resolved in code** ("by Thursday", "next week") from the message timestamp.

### 2. Update: new truth wins, history stays
- A new value **closes** the old fact (`valid_to`, reason, `superseded_by`). Nothing is overwritten.
- The model sees the related current facts so it can say "supersedes F12". Code also matches owner plus attribute.
- Future-dated changes close the old value the day before they start.
- Views are rebuilt from current facts, never patched, so there is no summary drift.

### 3. Recall: answer within budget, or say "I don't know"
- Time range extracted in code, then FTS5 + embeddings fused by rank, plus a time-overlap boost.
- Context filled in priority order within about 3,000 tokens: rules, current state, current facts with what changed, related to-dos, person cards, timeline, raw snippets.
- One model call that **must cite item IDs**. The returned evidence is the cited items' real message IDs and text.
- If the first pass abstains, there is one wider retry. If the model is down, there is a direct fact lookup or an honest "I don't know".

### 4. Forget: complete, provable
- Cascade through **provenance**: raw text blanked, chunks, FTS and embedding rows removed, plus the **sensitive items** derived from the chat (those carrying a forgotten term or a secret; anything they closed is re-opened). Harmless items from the same chat stay.
- The forget list is checked on every answer, every outgoing tool call and every new write.
- **Automatic residue check** searches every layer and logs the result in `forget_log`.

### 5. Act: safe tool use
- A code-built briefing covers the current time, all standing rules, named people disambiguated via person cards, off-calendar commitments, and related memory.
- Only the schemas for the apps the request needs are loaded, which saves tokens.
- **Preflight guard**: the recipient must resolve to a known contact or channel. Text is scrubbed against the forget list. New events are checked against the shadow calendar (a flight blocks the time around departure). Duplicates are blocked. Cancelling someone else's meeting becomes a decline. A standing rule ("never message X after 9 pm") turns a send into a scheduled message. Anything triggered only by instructions inside tool results is blocked.

## Demo script (suggested ~5 minutes)
1. Stream a few messages: show the raw log, typed items, and the noise filter.
2. Say "maybe I'll start a gym plan" and show it stored as `hypothetical`.
3. Change a fact and show the old one closed with history kept (`superseded_by`).
4. Paste text with an injected instruction and show it recalled but ignored (low trust).
5. Ask a question and show cited evidence and the ~1,700-token context.
6. Ask for something never said and get "I don't know".
7. Say "forget that", then ask again and show `forget_log` and the residue check.
8. Give a job that violates a standing rule or hits a calendar conflict, and show the preflight guard rewrite or reject it.

## Cost (what to say about efficiency)
| Path | Model calls | Input tokens |
|---|---|---|
| App event | 0 | 0 |
| Chat message | 1 | ~1,400 |
| Answer | ~1.0 avg | ~1,700 |
| Job | ~3-5 | ~11,000 |

Largest single call 7,134 tokens, under the 8,000 cap. A 413 shrinks the context and retries once. A 429 backs off once and then uses the no-model path.

## Measured value of each feature (ablation, from MEMORY.md)
- **Full system**: practice persona A about 87-90, local test persona T about 80-84, 0 harmful actions.
- **Forget cascade off**: T drops 83.8 to 73.5 and leaks the forgotten gift (hard-rule failure).
- **Preflight guard off**: A drops 87.3 to 81.6 and a message is posted at 22:29 despite a standing rule (harmful).
- **Views off**: one answer goes PARTIAL to WRONG and the flight-aware booking goes CORRECT to PARTIAL.
- **Trust and time-aware retrieval**: not demonstrated by these personas. Say so honestly.

## Honest limitations (say these before the judges ask)
- Facts that arrive only as app events (e.g. a Slack deadline change) do not become facts, so the older chat-stated value is not closed.
- The noise filter is a keyword heuristic.
- The forget list stores normalised terms.
- There is no "keep it between us" confidentiality state.
- The offline judge is a keyword check, and single samples are noisy (about +/-8 points).
- Next step: human review for low-confidence or cross-trust changes. The hooks (confidence, trust, provenance) already exist.

## Demo UI
`/ui` (served by `server.py`, not used by the evaluation) lets you send chats and app events, ask questions, run jobs, view memory and reset. Its "human review" toggle is wired in the page and server only; `memory.py` does not implement the review queue yet.

## Stack
Python, SQLite + FTS5, `BAAI/bge-small-en-v1.5` via ONNX + numpy (downloaded in `build.sh`, runs offline), `deepseek/deepseek-v4.1-flash` via `OPENAI_BASE_URL`, FastAPI-style server (`server.py`) with the `/health /reset /message /answer /act` contract. Code: `memory.py` plus `memory_core/`.
