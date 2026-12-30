# Changelog

All notable changes to `tap` are documented here. Format loosely follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added
- **Permission layer for `bash` (`tap.permissions`).** Each command is classified as *block* (blocklist match, refused without asking), *allow* (a plain read-only command: `ls`, `dir`, `pwd`, `git status`, `git diff`, `git log`, `git show`, with no shell operators, hidden characters or `--output`) or *ask* (everything else). It wraps the Harness `tool_executor`, so the Agent and Harness are unchanged.
  - REPL: the full command is shown before the question and runs only on `y`/`yes`; Enter or end of input means no. A command with non-printable characters is shown with `repr()` plus a warning, so a `\r` or ANSI code cannot make it look like another command. Ctrl+C at the prompt cancels the whole turn and the transcript stays valid.
  - One-shot: commands that need approval are refused without reading stdin (so `echo y | tap "..."` cannot approve them), and the refusal is printed to stderr with how to run it from the REPL.
  - An `ask` policy returns a `Decision` (`APPROVED`, `DECLINED` or `UNAVAILABLE`), not a `bool`. The command runs only when the answer `is Decision.APPROVED`; any other value, including one outside `Decision`, refuses it.
  - The model receives `ok=False` with the command, exactly one reason (the user declined at the prompt, or this mode cannot ask), and a "not approved, do not retry or rephrase it" message; a blocked command gets its own "blocked for safety" message. The `bash` tool description tells the model that most commands need the user's approval in a prompt it cannot see, so a refusal is not mistaken for an environment error.
  - `build_agent_and_harness` takes a required keyword-only `ask`; `_pick_ask` chooses the policy from the same condition `main` uses to pick the mode.
- **`/config` slash command.** Prints each setting's effective value and its source (`env var`, `.env`, `entered this session`, or `default`) plus the path of the `.env` being read. The API key is shown as its last 4 characters only.
- **`TAP_REQUESTS_PER_MINUTE` setting.** The Gemini provider always spaced model calls at least 6 s apart (10 per minute): `GeminiProvider` accepted a rate, but the CLI never passed one and `Settings` had no field for it, so a turn with several tool calls spent most of its time waiting (one session: 37 s for 4 calls, at least 24 s of it waiting). The rate is now a setting, default `10`; tap waits at least `60 / value` seconds between calls. `0` means no limit (a 429 from the API is then handled by retry), decimals are allowed, and a negative value is rejected when settings load. It is listed in `/config`, `.env.example` and the README. *(#10)*

### Changed
- An empty plan is shown as `(empty plan)` (in `/plan` and in the `update_plan` result) instead of a Vietnamese placeholder; the `ValueError` for empty path roots is in English too.
- `write` stores content byte for byte: on Windows it no longer turns each `\n` into `\r\n` (content that already has `\r\n` keeps it). `edit` still keeps the file's existing line endings and BOM.
- `write` and `edit` error messages say the file was not changed; a permission error suggests the file may be read-only or open in another program and asks the model to check with the user instead of retrying; a `UnicodeEncodeError` (e.g. a lone surrogate from a broken `\u` escape) gets its own message naming the bad characters.

### Removed
- **CLI UI language (`TAP_UI_LANGUAGE`, `--ui-language`, `UI_TEXT`/`ui_text()`).** CLI strings are English only again; the startup "Select UI language" prompt is gone.
- **Reply language setting (`TAP_LANGUAGE`).** The agent always replies in the language the user writes in; a fixed reply language can no longer be forced. The reply-language question is gone from the prompts shown when `GEMINI_API_KEY` is missing, and `/config` no longer lists `TAP_LANGUAGE`. A `TAP_LANGUAGE` left in an existing `.env` is ignored without an error.

### Fixed
- **Ctrl+C now repairs the transcript even when a tool call id was used before.** `cancel_pending_tool_calls()` used to treat a call as answered if *any* result in the transcript had its id; ids repeated across turns, so an interrupted call could stay unanswered and the next Gemini request failed with `INVALID_ARGUMENT`. It now checks only the last assistant message with tool calls and pairs results with calls by position. *(83a0376)*
- **Tool call ids are unique.** The Gemini provider keeps the id Gemini sends (`function_call.id`) or generates one with `uuid4`, instead of `call_<part index>_<tool name>`, and sends it back in both `FunctionCall` and `FunctionResponse`. *(bfb8876)*
- **`/resume` repairs a session cut off mid-turn.** If tap was killed while a tool ran, the session file ended with unanswered tool calls and the first request after `/resume` failed. They are now answered as cancelled on load, written to the resumed file, and the number repaired is printed. *(8c8df04)*

- **`bash` blocklist matches commands, not substrings.** Patterns are now regexes that match only in command position (start of the line or after `;`, `&`, `&&`, `|`, `||`). Harmless commands that used to be blocked now run (`grep -rn "shutdown" src`, `ruff format src`, `git commit -m "reformat code"`, `chmod -r file`, `echo x > /dev/null`), and destructive ones that slipped through are now blocked (`rm -f -r x`, `rm --recursive x`, `sudo<TAB>ls`, `git clean -fdx`, `git reset --hard`, `find . -delete`, `Remove-Item -Recurse`, the spaced fork bomb `:(){ :|:& };:`). A shell running a string (`bash -c '...'`, `cmd /c "..."`) is unwrapped and checked recursively. *(#4)*
- README and the `bash` tool description no longer claim that `bash` is confined to the project directory: it only starts there. *(#4)*
- **`write` and `edit` write files atomically.** They used to open the target with `"w"`, which empties it before writing, so an error mid-write (encoding, permission, disk) could leave it empty or half-written. Both now go through `atomic_write` (`tap/tools/_file_system.py`): write a temp file in the same directory, `fsync`, then `os.replace`. On any error the file keeps its old content, no temp file is left behind, and the model gets `ok=False` with "The file was not changed". *(F)*
- **`edit` reports an `old` that matches at overlapping positions as ambiguous.** Uniqueness was checked with `str.count`, which skips overlapping matches: `"aa"` in `"aaa"` counted once and the edit was applied, although it could mean `"Za"` or `"aZ"`. Matches are now counted by start position, and the `ambiguous` message gives that count ("found 3 times" for `"aa"` in `"aaaa"`, not 2). `old=""` with `new=""` now reports `empty_old` instead of `no_operation`. *(#5)*
- **`read` gives a correct hint after truncating a line longer than the cap.** The message said `has 2 chars` where 2 was the number of lines in the file, and gave no offset, so the model could not read past the long line. It now names the line, its real length and the next offset, e.g. `[truncated — line 1 of big.txt has 100000 chars, showing first 50000; continue with offset=2]`; the offset is left out when the truncated line is the last one. *(#3)*
- **`read` counts lines as editors do.** A trailing `\n` used to add an empty last line, so a 100-line file reported `remaining=1` after line 100, and a truncated last line still pointed to `offset=2`, which returned nothing. A single trailing newline now ends the last line instead of starting a new one; a real empty line before it is kept. *(G)*
- **`read` counts characters exactly at the `MAX_CHARS` cap.** One `\n` was counted for every line, although lines are joined with `\n` only between them, so a line of exactly `MAX_CHARS` characters was reported as truncated while shown whole. *(I)*
- **`read` no longer shows a UTF-8 BOM.** It kept the invisible `U+FEFF` at the start of line 1 while `edit` strips it before matching, so `old` copied from `read` was "not found", and reading again did not help. `read` now decodes with `utf-8-sig`; `edit` still writes the BOM back. *(J)*
- **`edit` rejects an empty `edits` list.** `edits: []` reported `Edited … (0 replacements)` with `ok=True` and rewrote the file unchanged. `EditArgs.edits` now requires at least one item, so the call fails at validation and the schema sent to the model carries `minItems: 1`. *(K)*
- **`edit` reports two edits with the same `old` as targeting the same text.** They were reported as an `overlap` to "merge into a single edit", which cannot resolve two different `new` values. They now get the reason `duplicated` and the message "replace the same text; keep only one of them". *(L)*
- **The `edit` tool description matches its schema.** It mentioned `old_text`, a field that does not exist (the schema has `edits[].old` / `edits[].new`), and the fields had no descriptions. The description now uses the real names, and `old` / `new` carry field descriptions the model sees in the JSON schema. *(E)*
- **Network errors are retried.** The retry loop caught only the SDK's `APIError` and `TimeoutError`, but the SDK lets `httpx` errors through unwrapped, and `httpx.ReadTimeout` is not a `TimeoutError`, so a dropped connection or a read timeout failed the turn on the first attempt. `httpx.TransportError` is now retried with the same backoff, except `LocalProtocolError` and `UnsupportedProtocol`, which fail the same way on every attempt. The final error names the exception class (`Gemini request failed: ConnectError: ...`), so a proxy's bare "403 Forbidden" is not mistaken for a Gemini permission error. `httpx` is declared as a direct dependency, since the provider imports it. *(#11)*
- **Provider errors no longer enter the transcript.** An error response was added as an assistant message, so tap's own error text (e.g. `[Gemini blocked…]`) was sent back as the model's words on the next turn; and when the provider raised, the user message stayed unanswered, so the next turn started with two user messages in a row. Now an error response is shown (its thinking and partial text, then the error) but not added, and the user message is added only when the first model call of the turn succeeds. Tool results from earlier calls in the same turn are kept, since those tools ran. *(#9)*
- **Gemini error responses keep what the model wrote, separate from tap's description.** `AssistantMessage` has a new `error` field for the description; `text` and `thinking` hold only what the model produced. A response cut off at `MAX_TOKENS` keeps its partial text, which used to be replaced by the description. `MALFORMED_FUNCTION_CALL`, `UNEXPECTED_TOOL_CALL` and `TOO_MANY_TOOL_CALLS` get their own descriptions. *(#9)*

### Security
- **`bash` no longer runs programs from the project directory by bare name on Windows.** cmd.exe looked for a program in the current directory before `PATH`, so after `write("git.bat", ...)` an allowlisted `git status` ran `git.bat`. The child process now gets `NoDefaultCurrentDirectoryInExePath=1` on top of a copy of the current environment. An explicit path (`.\git.bat`) still runs, but it is not on the allowlist, so the user is asked first.

### Internal
- `assert_no_orphaned_tool_calls` checks results by position and order instead of by id (it shared the bug it was meant to catch), and has its own tests in `tests/test_transcript_oracle.py`. *(83a0376)*
- `_is_dangerous` is tested with a two-way table (`MUST_BLOCK` / `MUST_ALLOW`) that calls the predicate directly, so no dangerous command is ever executed by the tests; known gaps are recorded as strict `xfail` cases. Every blocklist pattern is checked not to match the empty string. *(#4)*
- The permission layer is tested at three levels: `classify` tables in every direction (`AUTO_RUN`, `MUST_ASK`, block tables, and "everything `bash` blocks, `classify` blocks"), the wrapper with a fake `ask`/`inner`, and the wrapper inside a real Harness + Agent (Ctrl+C at the prompt leaves no unanswered tool call). A guard test feeds the wrapper every non-approving value, including wrongly typed ones (`True`, `"approved"`, `None`), since `Enum` members are always truthy; the refusal reasons are compared with shared constants, not guessed phrases. The `env=` argument of `subprocess.run` is guarded by a test that runs on every OS.
- `atomic_write` has its own tests (`tests/test_file_system.py`): the original survives a failed encode and a failed `os.replace`, the temp file is created next to the target, and `write`/`edit` report `ok=False` with the file unchanged.
- Test suite grew from 162 to 199 tests (PR 1), then to 284 (PR 3, part A; 2 of them expected failures), then to 394 (PR 3, part B; 3 expected failures), then to 414 (PR 4; 3 expected failures), then to 425 (PR 4, part 2; 3 expected failures), then to 469 (PR 6; 3 expected failures), then to 499 (PR 5; 3 expected failures).
- Provider failure tests in `tests/test_agent.py` run each case twice, once with a provider that raises and once with an error response (`FAILURES`), since both kinds of failure must follow the same transcript rules. The retry tests replace `time.sleep`, so the backoff adds no time to the suite.
- `tests/test_edit_tool.py` is grouped by what each test covers (`EditTool.execute` file handling, argument validation, several edits, line endings and BOM; schema; `apply_edits` matching, rejected edits, several edits; `_count_occurrences`).
- README explains the name: Think, Act, Perceive, the agent loop the project grew from.

## [0.4.0] 

### Added
- **`read`: offset/limit line-range paging.** `ReadArgs` gained `offset` (1-indexed start line) and `limit` (max lines), so the agent can page through large files instead of dumping the whole thing in one call. A per-call character cap (`MAX_CHARS = 50_000`) still applies on top of the line limit; a single line that alone exceeds the cap is truncated (`oversize` state) instead of being skipped or crashing. Output is annotated with metadata (`[offset=…, remaining=… — path]`) so the model knows whether to keep paging. *(56a2654)*
- **`edit`: atomic multi-edit with all-or-nothing validation.** `EditArgs.edits` is now a list — one call can carry several `old`/`new` replacements. Every replacement is validated against the *original* file content before anything is written: each `old` must match exactly once (`not_found`/`ambiguous`), overlapping replacement spans are rejected (`overlap`), and no-op or empty replacements are rejected (`no_operation`/`empty_old`). If any edit is invalid, nothing is written — no partial patch. *(e0c33b7)*

### Fixed
- **Interrupting a turn (Ctrl+C) no longer corrupts the next request.** If a run is cancelled after an assistant message with `tool_calls` was appended but before all results came back, `Agent.cancel_pending_tool_calls()` now synthesizes a `ToolResult(ok=False, content="cancelled by user")` for every orphaned call. Without this, an unresolved `function_call` would make the *next* Gemini request fail with `INVALID_ARGUMENT`. `AgentHarness.chat()` calls this cleanup in a `finally` block covering both normal completion and interruption. *(c86c263)*

### Internal
- Test files reorganized for clarity: `test_write_edit.py` split into `test_write_tool.py` + `test_edit_tool.py`; `test_read_bash.py` renamed to `test_bash_tool.py`. Added `tests/conftest.py` with a shared `assert_no_orphaned_tool_calls` fixture.
- Test suite grew from 122 to 158 tests.

## [0.3.0] 

### Added
- **Configurable agent reply language (`TAP_LANGUAGE`).** New setting: `auto` (mirror the user's language, default) or a forced code (`vi`/`en`/`ja`/`ko`). Implemented as a language directive appended to the system prompt in `build_system_prompt()`. *(2b263d5)*
- **CLI UI language (`TAP_UI_LANGUAGE`).** All CLI-facing strings (prompts, `/help`, error messages) were extracted into an `en`/`vi` string table (`UI_TEXT` in `cli.py`) with a `ui_text()` lookup helper. On first run with neither `--ui-language` nor `TAP_UI_LANGUAGE` set, the CLI now interactively asks the user to pick English or Vietnamese, and separately asks which reply-language mode the agent should use. *(7770ce8)*
- `--ui-language {en,vi}` CLI flag to set the interface language non-interactively.

### Fixed
- **Gemini provider no longer silently treats a blocked/truncated response as success.** `_parse_response()` now checks `finish_reason`: anything other than `STOP` (`SAFETY`, `RECITATION`, `PROHIBITED_CONTENT`, `SPII`, `BLOCKLIST`, `MAX_TOKENS`, or an unrecognized future value) is surfaced as `stop_reason="error"` with a human-readable message instead of being ignored. *(2342cf9)*
- Hardened `thought_signature` extraction/round-tripping in `_parse_response()` and `_messages_to_contents()` (the opaque, per-tool-call signature Gemini 2.5+ requires to be echoed back on the next turn), with much stronger regression coverage in `test_provider_retry.py`. *(0df6a9f)*
- `config.py`: corrected the `tap_ui_language`/`tap_language` field mapping/ordering so both settings resolve from the right environment variables. *(d1656cd)*

## [0.2.0] 

Initial recorded baseline (first commit into this repository) — the full "v4" architecture already in place:
- `Agent` as a pure generator-based loop decoupled from I/O; `AgentHarness` executing tools via a swappable `tool_executor`.
- Five tools: `read`, `write`, `edit`, `bash`, `update_plan`, all path-safety-checked through `tools/_paths.py`.
- Skills system (`SKILL.md` discovery + progressive disclosure) and `AGENTS.md` project-context injection.
- JSONL session persistence (`storage.py`) with resume/list/show support.
- Gemini provider with retry/backoff, rate limiting, and tunable thinking budgets.

---

*Versions correspond to `pyproject.toml`. Dates are commit dates, not necessarily publish/tag dates.*
