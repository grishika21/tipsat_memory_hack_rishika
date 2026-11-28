# MEMORY.md

A daily-chat assistant's memory plus the agent that acts on it. One SQLite file (FTS5), a local `bge-small-en-v1.5` embedding model (ONNX, numpy) and
`deepseek/deepseek-v4.1-flash` for reading chats, answering and driving tools. Code: `memory.py`, `memory_core/`. Full notes, numbers and tests: `MEMORY_DETAIL.md`.

## The six failure modes this design targets
Taken from the Tipsat "How memory breaks" slide; each is answered by a rule below.
| It... | Example | Answer here |
|---|---|---|
| saves junk | one flight search becomes "loves travelling" | only the user's quoted words become items; "maybe" is `hypothetical` (§1) |
| keeps stale facts | Pune, Hyderabad, Bengaluru all "home" | a new value closes the old one, history kept (§4) |
| drifts | "mildly spicy" becomes "loves very spicy" | verbatim quotes and qualifiers; views rebuilt from facts, never summaries (§4) |
| speaks at the wrong time | a peanut warning in a weather reply | retrieval pulls only the question's topic, people and time (§3) |
| can't truly forget | chat deleted, the summary remembers | provenance delete of sensitive items plus a residue check (§5) |
| trusts anything | a pasted page plants "pay account X" | trust by origin; the preflight guard blocks injected writes (§1, §6) |

## 1. What I store, and what I throw away
Three kinds of memory: **semantic** (`facts`: facts and preferences), **episodic** (`episodes`, countable records, dated timeline), **procedural** (`rules`: routines,
exceptions, standing instructions).
- **Raw log first.** Every message is saved before any model call, so a failure never loses it.
- **App events** are applied by plain code, one record per item (meetings, tasks, reminders, emails, docs, people, Slack), never deleted (a cancelled meeting gets a
  status). Only clear noise (bots, newsletters, notifications) keeps a one-line record. A Slack or email message with a date, deadline, place or status gets one extraction call.
- **Chats**: one model call turns the user's turns into typed items (fact, preference, plan, to-do, hypothetical, routine, exception, episode, standing instruction...), each
  with owner, **verbatim quote**, source message IDs, `valid_from/valid_to`, confidence and importance. Assistant turns are context only; an item with no user quote is dropped.
  "Maybe" ideas are `hypothetical`, never plans. Relative dates are resolved in code (+05:30).
- **Trust by origin.** User = high. Other people = medium: may set or close plain date, deadline, place and status facts, with attribution, never preferences, rules or actions.
  Pasted, forwarded or automated text = low: recalled, but it can never close a fact, create a rule or trigger a write.
- **Confidential facts** ("keep it between us"): usable in answers to the user, never shown to the act agent, blocked in any outgoing message.
- **Secrets are never kept.** Bank, card and ID numbers, passwords and OTPs are matched in code: they never become facts and are scrubbed from the indexed text.
- **My own actions are memory too.** Every successful write the agent makes is saved as an episode, a searchable record and its state row.

## 2. How it is stored and found
Tables: `messages`, `chunks`, `facts`, `episodes`, `rules` (+ FTS5), seven state tables, `state_history`, `provenance`, `forget_log`, `views`. Chunks are indexed together with
the facts extracted from them and the dates they mention. Retrieval = FTS5 + cosine fused by rank + a time-overlap boost, behind a swappable `Retriever`. Three views are
**rebuilt every time, never patched**: open loops, person cards and a shadow calendar (calendar plus commitments only mentioned in chat, such as a flight).
**Why a plain numpy index, not a vector DB:** the whole history is small (about 175 messages, a few hundred vectors), so an exact dot product over a matrix takes a fraction of a
millisecond and needs no approximate index. It runs in-process, so there is no extra service in the offline container. Above all, forgetting must remove rows exactly:
`VectorIndex.remove` drops them by id and the residue check lists any embedding with no live row, which is simple to prove on a matrix I own. If the model fails to load, a hash
embedding keeps search working. The `Retriever` interface lets a real vector DB replace it at larger scale.

## 3. Recall
Question -> time range from "now" (code) -> context packed in priority order within about 3,000 tokens (rules, current state, current facts with what changed, related to-dos,
person cards, timeline, raw snippets) -> one model call that must cite item IDs -> evidence is the cited items' real message text. Only the question's topic, people or time
pull memories in. Low confidence or nothing cited triggers one wider retry. Model down: direct fact lookup or an honest "I don't know". Every answer passes the forget filter.

## 4. How a fact changes
A new value **closes** the old fact (`valid_to`, reason, `superseded_by`); the old value stays as history, nothing is overwritten. The model sees related current facts so it can
say "supersedes F12", and code matches owner + attribute. A future-dated change closes the old value the day before. Quotes and qualifiers are kept as said; views are rebuilt from
current facts, never from an earlier summary, so there is no summary drift.

## 5. What a delete removes
A forget request finds the target messages. Through provenance it blanks their raw text and removes their chunks, FTS and embedding rows, plus the **sensitive items derived
from them**: facts, episodes, rules and state rows that carry a forgotten term or a secret, or quote a sentence that does (re-opening anything they closed). Other things learned
from the same chat stay. Anything else that merely mentions a term is deleted or redacted, views are rebuilt, and an automatic **residue check** searches every layer. Key terms go
on a forget list that filters every answer, outgoing tool call and write. Terms are plain words (3 at most, 4 per request); a person's name or a bare common word like "offer" is not
used. A term is lifted only by code, when the user, with no privacy cue, says it may be remembered again or gives new information about it; nothing deleted is restored.

## 6. The agent (`/act`)
Code builds a briefing first (time, all standing rules, people named, off-calendar commitments, related memory). Tool schemas load only for the apps the request needs. The loop
has at most 12 calls / 60,000 tokens / 82 s, and every write passes a **preflight guard in code**: the recipient must be a known contact or channel; text is scrubbed against the
forget list and confidential terms; new events are checked against the shadow calendar (a flight blocks until its arrival, else the end of the day); duplicates are blocked; structured
standing rules apply: "never message X after 9 pm" turns a send into a scheduled message and "always cc X" adds the cc; actions triggered only by instructions inside tool results are
blocked. A rejection goes back to the model within budget.

## 7. Context window and cost
Every call has an 8,000-input-token cap (tool schemas included) and a question has 4,000 in total, so history is never sent; code decides what enters each call.
- **Chat extraction (1 call, about 1,400 tokens):** the new message, the related current facts (so the model can say "supersedes F12") and the message timestamp. Assistant turns appear as context only.
- **Answer (about 1 call, 1,700 tokens, packed to about 3,000 at most):** filled in priority order, so what is cut is the least useful: rules, current state, current facts with what
  changed, related to-dos, person cards, timeline, raw snippets last. Dates carry "in N days" hints computed in code. A wider retry must fit the remaining budget.
- **Task (3-5 calls, about 11,000 tokens in total):** briefing (time, rules, people, commitments, related memory) plus tool schemas only for the apps the request needs.
- **App events:** plain code, no context at all. Largest call so far 7,134 tokens. A 413 shrinks the context and retries once; a 429 backs off once, then uses a no-model path.

## 8. Tools I coded with
Claude Code with Claude Sonnet 5.5 (allowed model). The initial plan came from a Claude chat. Raw sessions are in `prompt_history/`.

## 9. Results, and what each feature is worth
Full system, offline keyword judge and an LLM judge (A = practice persona; T and U = my own test personas, U built by `tests/make_persona_u.py`):
| Persona | Offline judge | LLM judge (mean / sd / range) | LLM questions | LLM jobs | Hallucinated (LLM / offline) |
|---|---|---|---|---|---|
| A | 90.5 | **98.7** / 1.9 / 96.0-100 | 99.8 | 97.0 (91-100) | 0 / 0 |
| T | 88.3 | **98.0** / 1.1 / 96.5-98.9 | 96.8 | 99.9 | 0 / 3 |
| U | 88.8 | **95.9** / 1.0 / 94.4-96.6 | 97.6 | 93.2 | 0 / 0 |

The LLM judge scores higher than the keyword judge, which marks correct paraphrases down. On T the keyword judge flags 3 answers as hallucinated and the LLM judge flags none.
The feature table below comes from the earlier offline-judge runs (one run per cell, noise about 4 points) and was not repeated with the LLM judge.
| feature OFF | A | T | verdict |
|---|---|---|---|
| preflight guard | **83.4** (one HARMFUL: message at 22:29 against a standing rule) | same | worth it |
| forget cascade + residue check | no real change | **leaks the forgotten gift** | prevents a real leak |
| precomputed views | 87.0 (flight clash missed) | same | worth it on A |
| trust, time-aware retrieval | no difference | no difference | not shown by scores; deterministic probes show the trust rules work |

## 10. Limitations and what I would do next
- Forget terms are chosen by the model. Code now drops person names, bare common words and long phrases, but an unusual over-broad term can still get through; the user can lift it.
- A forget removes the sensitive items, not everything learned from the same chat. That keeps harmless facts, but relies on spotting the sensitive sentence.
- A low-trust claim that conflicts with a trusted fact stays beside it, labelled untrusted.
- Contacts are looked up during `/act`, so recall answers may say "@handle" until a job has run. The keyword judge differs from the real one; scores are single-persona.
- **Demo UI** (`/ui`, not used by the evaluation): send messages and events, ask, run jobs, view memory. Its "human review" toggle and queue are wired in the server and page only; the memory
  side does not queue anything yet. Next: that review step for low-confidence or cross-trust changes, and a test that unrelated memories stay out of answers.
