# Brief

TASK: replace this line with the task sentence.

## Plan

Fill these lines before you freeze the brief. Keep each line under 15 words.

GOAL: what "done" means, in one sentence
SCOPE: the files or folders to touch
OUT: one sentence that describes one output line
OUT_COLUMNS: the exact CSV columns, comma separated, or "none"
CHECK: one shell command that proves the work, or "none"
HARNESS: one script that produces OUT, written by the router only, or "none"
DONE: one sentence that proves the ticket is finished

## Rules

1. Read-only. Change no repository file, unless TASK says to.
2. Use `rg`, not grep. Never use heredocs.
3. Shell only through `execute_javascript`: `await tools.call("shell", {command, timeout_secs})`.
   Pass `timeout_secs` above 60 s. Never repeat a call; on a timeout check status, do not retry.
4. Stay inside SCOPE and inside your own board row.
5. If HARNESS is not "none", run it. Do not write another script.
6. `rm`, `git push`, deploy, and spending money are not allowed. The user must ask separately.
7. You may start 2 search subagents (pair/sub.yaml, 100 turns). Never a reasoning task.
   A subagent must not write files. Open every line it gives you.

## Board

`pilot/board.md` is the dispatch table: `ticket | files | worker | status | deps | eval`.
Work only rows where `worker` is your role. `files` = `-` means the whole SCOPE.
Never edit `board.md`, `brief.locked.md`, or the other worker's files.

## Output

Write only `pilot/out/<role>.out`. Max 40 lines. No report, no closing words.
Header first when OUT_COLUMNS is set; one row per finding; a wrong header fails the merge.
If OUT_COLUMNS is "none", one plain line per result. Nothing found: leave it empty.
After each batch: `status.py <pilot> --beat <role>`.
At the end: `status.py <pilot> --done <role> <eval_exit>`.

## Stop

Stop at 40 lines or when your row is done. Retry once, never more.

## Style

Write in Simplified Technical English: simple words, short sentences.
