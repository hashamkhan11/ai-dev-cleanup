---
name: ai-dev-cleanup
description: Safely find and remove junk left behind by AI-assisted development (node_modules, .venv, build/cache folders, backup and log files, AI scratch scripts and summary docs, model and package caches) to free disk space on laptops and external drives. Use when the user asks to clean up projects, free disk space, remove node_modules or leftovers, or tidy a drive after coding with AI.
---

# AI Dev Cleanup

Coding with AI agents leaves three kinds of clutter:

1. **Regenerable folders**: `node_modules`, `.venv`, `__pycache__`, `.next`, `target`, `dist`, `build`, test caches. Big, and rebuilt by one install command.
2. **Agent leftovers**: `*.bak`, `*.orig`, `*.log`, aider history, plus scratch files such as `debug_*.py`, `*_v2.py`, `tmp_*` and AI write-ups such as `IMPLEMENTATION_SUMMARY.md` or `FIX_PLAN.md`.
3. **Global caches**: Hugging Face and Ollama models, pip, npm, uv, pnpm, Playwright browsers, Docker. Often the biggest of all.

Everything goes through `scripts/cleanup.py`. It uses only the Python standard library and runs on Linux, macOS and Windows.

## Hard rules

- Never delete with `rm -rf`, `del` or your own code. Only use `cleanup.py`, which skips git-tracked files, checks that folders can be regenerated, and keeps an undo record.
- Never run `clean --apply`, `purge --apply` or any global cache command until the user has seen what will be removed and said yes.
- Show every REVIEW item to the user by name. Those files may be real work (for example, a `*_PLAN.md` the user wants to keep). Clean REVIEW items only when the user picks them.
- Don't target a filesystem root, a system folder or the whole home folder without asking first. Prefer the user's projects folder or a specific drive folder.
- Leave secrets and config (`.env`, keys, `.claude/`, `.cursor/`, IDE settings) alone. The script never flags them; don't add them yourself.

## Workflow

Set `S=<this skill folder>/scripts/cleanup.py` and run it with `python3` (on Windows, `python`).

1. **Ask where to look** if the user didn't say: a project, a projects folder (such as `~/code`) or an external drive (`/Volumes/X`, `/media/...`, `D:\`). Ask whether projects they're working on right now should be skipped. If so, add `--older-than 30`.
2. **Scan** (changes nothing):
   `python3 $S scan <path> [--older-than DAYS]`
   Add `--json` when you need exact paths.
3. **Report** to the user in a short table: total SAFE size, total REVIEW size, the biggest items, and every REVIEW item by name. Say that SAFE dependency folders come back with `npm install`, `pip install -r requirements.txt`, `uv sync`, `cargo build` and so on.
4. **Confirm and clean.** Preview first, then apply:
   - `python3 $S clean <path> [--older-than DAYS]` (dry run)
   - `python3 $S clean <path> --apply`: moves SAFE items into `<path>/.ai-cleanup-trash/<session>`. This is instant on the same disk, and everything is restorable.
   - Add `--free-now` to delete SAFE dependency folders outright and free the space at once. Suggest this when the user's goal is disk space, since these folders can always be rebuilt.
   - For REVIEW items the user picked, write those paths into a text file, one per line, then run `python3 $S clean <path> --paths picks.txt --apply`. Paths the scanner didn't flag are ignored.
   - Use `--category deps` or `--category leftovers` to limit a run.
5. **Tell the user how to undo**: `python3 $S restore <session>`. Quarantined space is only freed by purging: `python3 $S purge --older-than 7` (dry run), then add `--apply`. Offer to purge now if they're sure.
6. **Global caches** (optional, report only): `python3 $S caches`. Show the sizes and each tool's official clean command. Run a command only for the caches the user picks. For model caches (Hugging Face, Ollama), ask which models to keep; don't wipe them.
7. **Finish** with the space freed, the session id, and the restore and purge commands.

## Other commands

- `python3 $S list`: past sessions and whether each can still be restored.
- Set the environment variable `AI_CLEANUP_HOME` to store session records somewhere other than `~/.ai-dev-cleanup`.

## When something looks wrong

- A folder the user needs got flagged: restore the session and tell them. Folders committed to git are never flagged, so suggest committing or renaming it.
- A file is locked (Windows) or permission is denied: the script reports it and carries on. Ask the user to close the app holding it, then run again.
- No git available: leftover files are all marked REVIEW, because the script can't prove they aren't part of the project. That's expected.
