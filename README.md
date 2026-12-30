# tap

> A minimal terminal-based coding agent: it reads and edits files, runs shell commands, plans multi-step work on its own, loads skills on demand, and remembers context across sessions.

tap is a coding agent rebuilt from scratch to understand how these systems actually work under the hood. It's inspired by [tau](https://github.com/huggingface/tau), and deliberately kept small — a clear architecture and a real test suite matter more here than feature count.

The name follows the agent loop the project grew from: **T**hink (the model reasons about the task), **A**ct (it calls a tool), **P**erceive (the tool's result goes back to the model), and repeat until the task is done.

**Python 3.12+ · Gemini · 499 tests (no API key required to run them)**

## Features

- **Five tools** — `read`, `write`, `edit`, `bash`, and `update_plan`, which lets the agent break a large task into a checklist and track its own progress.
- **Line-range paging for `read`** — `offset`/`limit` let the agent page through large files instead of dumping the whole thing; oversize single lines are truncated safely instead of blowing the context budget. Whenever output stops early, a hint gives the offset of the next unread line. Lines are counted as editors count them (a trailing newline adds no empty line), and a UTF-8 BOM is not shown, so text copied from `read` matches what `edit` searches.
- **Atomic multi-edit for `edit`** — a single call can carry several `old`/`new` replacements; every one is validated (unique match, no overlaps or duplicate targets, no no-ops, at least one edit) against the original content before anything is written, so a bad replacement never leaves a file half-patched. The file keeps its line endings and BOM, and is replaced atomically.
- **Skills (progressive disclosure)** — drop a `SKILL.md` under `.agents/skills/` or `.tap/skills/` (project or user-level) and its name + description are injected into the system prompt as an index; the agent reads the full file with the `read` tool only when a task actually matches it.
- **Project context via `AGENTS.md`** — if present at the project root, its contents are injected into the system prompt automatically.
- **Tunable reasoning** — Gemini's thinking can be set across five levels (`off`/`low`/`medium`/`high`/`dynamic`), with the model's "thought" process shown separately (and dimmed) from its answer.
- **Replies in your language** — the agent answers in whatever language you write in.
- **Persistent memory** — every session is written to JSONL as it happens (crash-safe, append-only) and can be listed, reviewed, or resumed later via slash commands.
- **Two modes** — an interactive REPL with slash commands, and a pipe-friendly one-shot mode (`tap "prompt"`) for scripting.
- **Permission layer for `bash`** — every shell command the model wants to run is sorted into one of three classes before anything runs:
  - **block**: a regex blocklist of common destructive commands (`rm -r`, `sudo`, `format`, `git reset --hard`, …), matched in command position. Refused without asking.
  - **allow**: a short list of plain read-only commands (`ls`, `dir`, `pwd`, `git status`, `git diff`, `git log`, `git show`) with no shell operators (`& | ; < > $` and backtick), no hidden characters, and no `--output`. Runs without asking.
  - **ask**: everything else. In the REPL you see the full command and answer `y` or `N` (the default is no; Ctrl+C cancels the whole turn). In one-shot mode nobody may be there to answer, and stdin can be a pipe (`echo y | tap …`), so these commands are refused and reported on stderr. Either way the model is told which of the two happened (you declined, or no one could be asked), so it does not guess.
- **Basic safety** — `read`/`write`/`edit` are confined to the project directory (plus configured skill roots for `read` only); `bash` starts in the project directory but is not confined to it. On Windows, `bash` never runs a program from the project directory by its bare name, so a `git.bat` written there cannot stand in for the real `git`. This is a safety net against mistakes, not a sandbox: `write`/`edit` still create files without asking.
- **Network resilience and rate limiting** — failures that may clear up on their own are retried up to 5 times with exponential backoff (1, 2, 4, 8, 16 s, plus a little random jitter): rate limits (HTTP 429), server errors (500, 502, 503, 504), timeouts, and network errors such as a dropped connection or a proxy failure. Anything else (a bad request, an invalid API key, a malformed URL) is reported at once, naming the error class. Separately, model calls are spaced out on the client side so a long turn does not hit the API's per-minute limit in the first place; the rate is configurable (`TAP_REQUESTS_PER_MINUTE`, see [Configuration](#configuration)).

## Slash commands (REPL mode)

| Command | Description |
|---|---|
| `/help` | Show the command list |
| `/config` | Show each setting's effective value and where it comes from |
| `/plan` | View the current plan (from `update_plan`) |
| `/sessions` | List saved sessions |
| `/show [id]` | Review a session's content (defaults to the current one) |
| `/resume <id>` | Load a past session and keep chatting in it; its plan is restored |
| `/clear`, `/new` | Start a new session with an empty plan. The old session stays saved, so `/resume <id>` can reopen it |
| `/exit`, `/quit` | Exit tap |

## Design notes

- **`Agent` is a pure loop.** It never touches the SDK, the filesystem, or I/O — everything flows through the generator's `.send()`. That makes the entire control flow testable with a fake provider, offline.
- **The tool hook point is isolated.** `AgentHarness` drives the Agent generator and calls a single `tool_executor` function; adding confirmation prompts, logging, or a sandbox means wrapping that one function, the core stays untouched. The permission layer ([permissions.py](src/tap/permissions.py)) is built exactly this way: it wraps the tool registry's executor, and each run mode passes its own `ask` policy (terminal prompt for the REPL, always-refuse for one-shot).
- **Allowlist plus blocklist, and "ask" by default.** Neither dangerous nor safe commands can be listed in full. A blocklist that misses a dangerous command lets it run silently; an allowlist that misses a safe command only costs one extra question. So anything on neither list is asked about, and errors fall on the safe side.
- **`update_plan` rewrites the whole plan on each call** rather than mutating individual steps, so the agent can re-plan mid-task naturally.
- **Providers are a Protocol and tool arguments are validated with pydantic**, so a malformed response from the LLM produces a clean error instead of a crash.
- **Path safety is centralized.** Every filesystem tool resolves paths through one helper that rejects anything outside the allowed roots — `write`/`edit` are locked to the project directory; `read` is additionally allowed inside configured skill roots, on the principle of least privilege. `bash` is the exception: it only *starts* in the project directory, since a shell command can reach any path.
- **Interrupting a turn never corrupts the transcript.** If a run is cancelled mid-tool-call (Ctrl+C), or tap is killed and the session is resumed later, every tool call left without a result gets a synthetic "cancelled" result, so the next provider request stays valid.
- **Provider errors never enter the transcript.** The transcript holds only what the model said and what the tools returned. When a response is blocked, cut off at the token limit, or ends in another error, tap shows whatever the model produced (its thinking and partial text) followed by the error, but stores none of it: the error text is written by tap, and sending it back on the next turn would present it as the model's own words. If the first model call of a turn fails, the user's message is not stored either, so the next turn never starts after an unanswered message (two user messages in a row). Tool results from earlier in the same turn are kept, since those tools really ran.

## Quick start

```bash
uv sync
cp .env.example .env                 # add your GEMINI_API_KEY
uv run tap                           # REPL
uv run tap "explain storage.py"      # one-shot
uv run pytest                        # run the tests
```

## Configuration

All settings are read from `.env` (or real environment variables) via `Settings` in [config.py](src/tap/config.py). See [.env.example](.env.example) for the full list with defaults:

| Variable | Default | Description |
|---|---|---|
| `GEMINI_API_KEY` | *(required)* | Gemini API key — get one at [aistudio.google.com/apikey](https://aistudio.google.com/apikey) |
| `TAP_MODEL` | `gemini-2.5-flash` | Gemini model to use |
| `TAP_MAX_ITERATIONS` | `10` | Max tool-call loop iterations per turn (1–50) |
| `TAP_THINKING` | `dynamic` | Gemini thinking level: `off` \| `low` \| `medium` \| `high` \| `dynamic` |
| `TAP_REQUESTS_PER_MINUTE` | `10` | Max model calls per minute; tap waits at least `60 / value` seconds between calls. `0` = no limit. Decimals are allowed (`0.5` = one call every 2 minutes); negative values are rejected |

`.env` is read from the directory you run `tap` in, so each repo keeps its own config (and its own API key). If `GEMINI_API_KEY` is missing, the CLI prompts for the key and the model for that run instead of failing outright. Type `/config` in the REPL to see each setting's effective value and where it comes from (env var, `.env`, entered this session, or default).

### Request rate

`TAP_REQUESTS_PER_MINUTE` is an upper bound, not a target: tap makes only the calls a task needs, and the setting only stops them from coming too close together. The gap is measured from the start of one call to the start of the next, so the wait is shorter when the model is slow to answer, and there is none when a reply takes longer than the gap.

- **`10` (default)** is a cautious value meant for a free-tier key, which has a low per-minute limit. The cost is waiting up to 6 s between calls even when the API has room to spare.
- **Higher, or `0`**, suits a key with a higher limit. With `0` there is no wait at all, and if the API does return a rate-limit error (429), tap backs off and retries (see [Features](#features)).
- **Lower** if your key's limit is below 10 calls per minute. Check the current limits for your project in Google AI Studio; they change over time.

Retrying does not help when the 429 comes from a daily quota rather than a per-minute one: tap still retries, and reports the error after the backoff (about 31 s).

---

*Architecture referenced from [tau](https://github.com/huggingface/tau) — and, through it, Pi and Claude Code. This is an independent reimplementation built for learning.*
