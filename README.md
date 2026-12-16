# ai-dev-cleanup

A Claude skill and a standalone script that safely clean up the junk AI-assisted development leaves on your disks and external drives.

Each AI coding session can leave behind `node_modules`, virtualenvs, build caches, `*.bak` and `*.orig` files, `debug_*.py` scratch scripts, `IMPLEMENTATION_SUMMARY.md` write-ups and gigabytes of model caches. This tool finds them, tells you what's safe, and removes them with an undo button.

## Why it's safe

| Guard | What it does |
|---|---|
| Dry run by default | Nothing changes without `--apply` |
| Git-aware | Never touches a file or folder tracked by git |
| Regenerable check | `node_modules` is flagged only next to a `package.json`, `.venv` only next to a requirements or pyproject file, `target` only next to `Cargo.toml`, and so on |
| SAFE vs REVIEW | Scratch scripts and AI docs are never cleaned unless you pick them |
| Quarantine + restore | Items are moved, not deleted, so `restore <session>` undoes everything |
| Scoped | `clean` only acts on items the scanner flagged and refuses filesystem roots |
| No dependencies | Python 3.8+ standard library; Linux, macOS, Windows |

## Use it as a Claude skill

- **Claude Code**: `git clone https://github.com/hashamkhan11/ai-dev-cleanup ~/.claude/skills/ai-dev-cleanup` (or copy the `ai-dev-cleanup` folder to `~/.claude/skills/`), then ask *"clean up my ~/code folder"*.
- **Claude app**: download [`ai-dev-cleanup.skill`](https://github.com/hashamkhan11/ai-dev-cleanup/raw/main/ai-dev-cleanup.skill) and upload it in your Skills settings, then ask Claude to clean up a folder.

Claude scans first, shows you SAFE and REVIEW items, and cleans only after you say yes.

## Use it without Claude

```bash
python3 scripts/cleanup.py scan ~/code                          # report only
python3 scripts/cleanup.py scan /Volumes/MyDrive --older-than 30   # skip active projects
python3 scripts/cleanup.py clean ~/code                         # preview
python3 scripts/cleanup.py clean ~/code --apply                 # quarantine SAFE items
python3 scripts/cleanup.py clean ~/code --apply --free-now      # delete regenerable deps now
python3 scripts/cleanup.py list                                 # sessions
python3 scripts/cleanup.py restore 20261217-021123              # undo
python3 scripts/cleanup.py purge --older-than 7 --apply         # free quarantined space
python3 scripts/cleanup.py caches                               # HF/Ollama/pip/npm/uv/Docker report
```

## What it finds

- **Dependencies & builds**: node_modules, .venv/venv, __pycache__, .pytest_cache, .mypy_cache, .ruff_cache, .tox, .next, .nuxt, .svelte-kit, .turbo, .parcel-cache, .vite, coverage, htmlcov, target, .gradle, .kotlin, .cxx, .dart_tool, Pods, dist, build
- **Leftovers (SAFE)**: *.bak, *.orig, *.rej, *.swp, *~, *.log, *.tmp, .DS_Store, Thumbs.db, aider history and caches
- **Leftovers (REVIEW)**: debug_*, scratch*, tmp_*, *_v2.*, *_fixed.*, *_old.*, *_SUMMARY.md, IMPLEMENTATION_*.md, *_PLAN.md, FIX_*.md, *_REPORT.md and similar AI write-ups
- **Global caches (report only)**: npm, pnpm, Yarn, pip, uv, Hugging Face, Ollama, PyTorch hub, Playwright, Puppeteer, Go, Cargo, Gradle, Maven, Docker

Contributions with new patterns are welcome. Please keep the rule that nothing is SAFE unless it can be regenerated or is clearly disposable.

## License

MIT
