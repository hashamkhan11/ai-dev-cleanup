#!/usr/bin/env python3
"""
ai-dev-cleanup - find and safely remove the junk that AI-assisted development leaves behind.

Safety model
  * Dry run by default: nothing changes without --apply.
  * Never touches files tracked by git.
  * Dependency/build folders are only flagged when the file that regenerates them
    sits next to them (node_modules needs package.json, .venv needs pyproject/requirements, ...).
  * Leftovers outside a git repo, or ones that need judgment, are marked "review", not "safe".
  * Cleaning moves items to a quarantine folder (instant, same disk) with a manifest,
    so every session can be restored. `purge` frees the space for good later.
  * `clean` only acts on items the scanner itself flagged, never on arbitrary paths.

Standard library only. Works on Linux, macOS and Windows (Python 3.8+).
"""
import argparse
import fnmatch
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

VERSION = "1.0.1"
HOME = Path.home()
STATE_DIR = Path(os.environ.get("AI_CLEANUP_HOME", HOME / ".ai-dev-cleanup"))
SESSIONS_DIR = STATE_DIR / "sessions"
TRASH_NAME = ".ai-cleanup-trash"

PY_MARKERS = ["pyproject.toml", "requirements.txt", "requirements-dev.txt", "setup.py",
              "setup.cfg", "Pipfile", "uv.lock", "poetry.lock", "environment.yml"]
JS_MARKERS = ["package.json"]

# folder name -> files that must exist beside it (None = always safe to regenerate)
DEP_DIRS = {
    "node_modules": JS_MARKERS,
    ".venv": PY_MARKERS,
    "venv": PY_MARKERS,
    "__pycache__": None,
    ".pytest_cache": None,
    ".mypy_cache": None,
    ".ruff_cache": None,
    ".hypothesis": None,
    "htmlcov": None,
    ".tox": ["tox.ini", "pyproject.toml", "setup.cfg"],
    ".nox": ["noxfile.py"],
    ".next": JS_MARKERS,
    ".nuxt": JS_MARKERS,
    ".output": JS_MARKERS,
    ".svelte-kit": JS_MARKERS,
    ".turbo": JS_MARKERS,
    ".parcel-cache": JS_MARKERS,
    ".vite": JS_MARKERS,
    ".expo": JS_MARKERS,
    ".angular": ["angular.json"],
    "coverage": JS_MARKERS,
    "target": ["Cargo.toml", "pom.xml"],
    ".gradle": ["build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts"],
    ".kotlin": ["build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts"],
    ".cxx": ["build.gradle", "build.gradle.kts"],
    ".dart_tool": ["pubspec.yaml"],
    "Pods": ["Podfile"],
    "dist": JS_MARKERS + ["pyproject.toml", "setup.py"],
    "build": JS_MARKERS + ["pyproject.toml", "setup.py", "CMakeLists.txt",
                           "build.gradle", "build.gradle.kts", "pubspec.yaml"],
}

# (label, risk, patterns). Leftovers are only ever flagged if git does not track them.
LEFTOVERS = [
    ("backup / merge files", "safe",
     ["*.bak", "*.orig", "*.rej", "*~", "*.swp", "*.swo", "*.backup", "*_backup.*", "*.bak.*"]),
    ("logs & temp files", "safe",
     ["*.log", "nohup.out", "*.tmp", "*.temp", ".DS_Store", "Thumbs.db", "desktop.ini"]),
    ("AI tool caches", "safe",
     [".aider.chat.history.md", ".aider.input.history", ".aider.tags.cache.v*", ".aider.llm.history"]),
    ("AI scratch scripts", "review",
     ["debug_*.*", "scratch*.*", "tmp_*.*", "temp_*.*", "quick_test*.*", "test_output*",
      "*_old.*", "*_new.*", "*_fixed.*", "*_v2.*", "*_v3.*", "*_copy.*", "*.old"]),
    ("AI summary / report docs", "review",
     ["*_SUMMARY.md", "SUMMARY_*.md", "IMPLEMENTATION_*.md", "*_IMPLEMENTATION.md",
      "CHANGES_*.md", "*_CHANGES.md", "*_REPORT.md", "FIX_*.md", "*_FIX.md", "*_FIXES.md",
      "*_PLAN.md", "PLAN_*.md", "*_ANALYSIS.md", "*_NOTES.md", "REFACTOR*.md", "MIGRATION_*.md"]),
]

SKIP_ANYWHERE = {".git", ".hg", ".svn", TRASH_NAME, "$RECYCLE.BIN", "System Volume Information",
                 ".Trashes", ".Trash", ".Spotlight-V100", ".fseventsd", ".DocumentRevisions-V100"}
SKIP_IN_HOME = {"Library", "AppData", ".cache", ".npm", ".pnpm-store", ".yarn", ".cargo", ".rustup",
                ".local", ".gradle", ".m2", ".ollama", ".docker", ".vscode", ".cursor", ".config",
                "Applications", "go", ".pyenv", ".nvm", ".conda", "miniconda3", "anaconda3",
                "snap", ".android", ".dartServer", ".ai-dev-cleanup"}


# ---------------------------------------------------------------- helpers
def human(n):
    n = float(n)
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def dir_size(path):
    total, stack = 0, [path]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        else:
                            total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total


def _force_remove(func, path, _exc):
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass


def rmtree(path):
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_force_remove)
    else:
        shutil.rmtree(path, onerror=_force_remove)


def is_dangerous_root(p):
    p = Path(p).resolve()
    return p == Path(p.anchor) or p in {Path("/usr"), Path("/etc"), Path("/bin"), Path("/System"),
                                        Path("/Windows"), Path("C:/Windows")}


class Repo:
    """Tracked files of one git repo, loaded once."""

    def __init__(self, root):
        self.root, self.files, self.dirs, self.ok = root, set(), set(), False
        try:
            out = subprocess.run(["git", "-C", root, "ls-files", "-z"],
                                 capture_output=True, timeout=120)
            if out.returncode == 0:
                self.ok = True
                for f in out.stdout.decode("utf-8", "replace").split("\0"):
                    if f:
                        self.files.add(f)
                        parts = f.split("/")
                        for i in range(1, len(parts)):
                            self.dirs.add("/".join(parts[:i]))
        except (OSError, subprocess.SubprocessError):
            pass

    def tracked(self, path, is_dir):
        rel = Path(os.path.relpath(path, self.root)).as_posix()
        return rel in self.dirs if is_dir else rel in self.files


def enclosing_repo_root(path):
    try:
        out = subprocess.run(["git", "-C", str(path), "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, timeout=30)
        if out.returncode == 0 and out.stdout.strip():
            return os.path.normpath(out.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def match_leftover(name):
    for label, risk, patterns in LEFTOVERS:
        for pat in patterns:
            if fnmatch.fnmatchcase(name, pat):
                return label, risk
    return None


# ---------------------------------------------------------------- scanning
def scan(root, older_than_days=0, include_leftovers=True):
    root = os.path.abspath(root)
    sys.setrecursionlimit(20000)
    repos, activity_cache, findings = {}, {}, []
    now = time.time()
    home = str(HOME)

    def project_activity(d):
        """Newest mtime among a project's direct entries, ignoring dependency folders."""
        if d not in activity_cache:
            newest = 0
            try:
                for e in os.scandir(d):
                    if e.name in DEP_DIRS or e.name in SKIP_ANYWHERE:
                        continue
                    try:
                        newest = max(newest, e.stat(follow_symlinks=False).st_mtime)
                    except OSError:
                        pass
            except OSError:
                pass
            activity_cache[d] = newest
        return activity_cache[d]

    def too_recent(ts):
        return older_than_days > 0 and (now - ts) < older_than_days * 86400

    def add(path, category, risk, reason, is_dir, last_active):
        findings.append({"path": path, "category": category, "risk": risk, "reason": reason,
                         "is_dir": is_dir, "last_active": last_active,
                         "size": dir_size(path) if is_dir else os.path.getsize(path)})

    def visit(d, repo):
        try:
            entries = list(os.scandir(d))
        except OSError:
            return
        names = {e.name for e in entries}
        if ".git" in names and d not in repos:
            repos[d] = Repo(d)
        if d in repos:
            repo = repos[d]
        for e in entries:
            try:
                if e.is_symlink():
                    continue
                is_dir = e.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_dir:
                if e.name in SKIP_ANYWHERE or (d == home and e.name in SKIP_IN_HOME):
                    continue
                tracked = repo is not None and repo.ok and repo.tracked(e.path, True)
                is_venv = os.path.isfile(os.path.join(e.path, "pyvenv.cfg"))
                if e.name in DEP_DIRS or is_venv:
                    markers = DEP_DIRS.get(e.name, PY_MARKERS)
                    regenerable = markers is None or any(m in names for m in markers)
                    if tracked:
                        continue  # committed on purpose: leave it alone
                    if regenerable or is_venv:
                        act = project_activity(d)
                        if not too_recent(act):
                            if regenerable:
                                add(e.path, "deps", "safe", f"regenerable {e.name}", True, act)
                            else:
                                add(e.path, "deps", "review",
                                    "virtualenv with no requirements file beside it", True, act)
                        continue
                visit(e.path, repo)
            elif include_leftovers:
                hit = match_leftover(e.name)
                if not hit:
                    continue
                label, risk = hit
                if repo is None or not repo.ok:
                    risk = "review"  # cannot prove it is not part of the project
                elif repo.tracked(e.path, False):
                    continue
                try:
                    mtime = e.stat(follow_symlinks=False).st_mtime
                except OSError:
                    continue
                if not too_recent(mtime):
                    add(e.path, "leftovers", risk, label, False, mtime)

    start_root = enclosing_repo_root(root)
    start_repo = None
    if start_root and start_root != root:
        start_repo = repos.setdefault(start_root, Repo(start_root))
    visit(root, start_repo)
    findings.sort(key=lambda f: f["size"], reverse=True)
    return findings


# ---------------------------------------------------------------- global caches (report only)
def global_caches():
    local = Path(os.environ.get("LOCALAPPDATA", HOME / "AppData" / "Local"))
    mac = HOME / "Library" / "Caches"
    xdg = Path(os.environ.get("XDG_CACHE_HOME", HOME / ".cache"))
    items = [
        ("npm cache", [HOME / ".npm" / "_cacache", local / "npm-cache"], "npm cache clean --force"),
        ("pnpm store", [HOME / ".local/share/pnpm/store", local / "pnpm/store", HOME / "Library/pnpm/store"], "pnpm store prune"),
        ("Yarn cache", [xdg / "yarn", mac / "Yarn", local / "Yarn/Cache"], "yarn cache clean"),
        ("pip cache", [xdg / "pip", mac / "pip", local / "pip/Cache"], "pip cache purge"),
        ("uv cache", [xdg / "uv", mac / "uv", local / "uv/cache"], "uv cache clean"),
        ("Hugging Face models/datasets", [xdg / "huggingface", HOME / ".cache/huggingface"], "huggingface-cli delete-cache   (pick models interactively)"),
        ("Ollama models", [HOME / ".ollama/models"], "ollama list  then  ollama rm <model>"),
        ("PyTorch hub", [xdg / "torch"], "delete models you no longer use from this folder"),
        ("Playwright browsers", [xdg / "ms-playwright", mac / "ms-playwright", local / "ms-playwright"], "npx playwright uninstall --all"),
        ("Puppeteer browsers", [xdg / "puppeteer", HOME / ".cache/puppeteer"], "delete this folder; it re-downloads on next use"),
        ("Go build cache", [xdg / "go-build", mac / "go-build", local / "go-build"], "go clean -cache"),
        ("Cargo registry", [HOME / ".cargo/registry"], "cargo install cargo-cache && cargo cache --autoclean"),
        ("Gradle caches", [HOME / ".gradle/caches"], "stop Gradle daemons, then delete this folder"),
        ("Maven repository", [HOME / ".m2/repository"], "delete this folder when no builds are running"),
    ]
    seen, report = set(), []
    for name, paths, cmd in items:
        for p in paths:
            p = Path(p)
            if p.is_dir() and p.resolve() not in seen:
                seen.add(p.resolve())
                report.append({"name": name, "path": str(p), "size": dir_size(str(p)), "command": cmd})
    if shutil.which("docker"):
        try:
            out = subprocess.run(["docker", "system", "df"], capture_output=True, text=True, timeout=30)
            if out.returncode == 0:
                report.append({"name": "Docker (images, containers, build cache)", "path": "docker system df",
                               "size": None, "command": "docker system prune   (add -a to drop unused images)",
                               "detail": out.stdout.strip()})
        except (OSError, subprocess.SubprocessError):
            pass
    report.sort(key=lambda r: r["size"] or 0, reverse=True)
    return report


# ---------------------------------------------------------------- output
def print_report(findings, root, limit):
    if not findings:
        print("Nothing to clean. This location is already tidy.")
        return
    groups = {}
    for f in findings:
        groups.setdefault((f["risk"], f["category"]), []).append(f)
    order = [("safe", "deps"), ("safe", "leftovers"), ("review", "deps"), ("review", "leftovers")]
    titles = {("safe", "deps"): "SAFE - regenerable dependency & build folders",
              ("safe", "leftovers"): "SAFE - backups, logs, temp files, AI tool caches",
              ("review", "deps"): "REVIEW - environments that may not be reproducible",
              ("review", "leftovers"): "REVIEW - likely AI leftovers, confirm before removing"}
    for key in order:
        items = groups.get(key)
        if not items:
            continue
        total = sum(i["size"] for i in items)
        print(f"\n{titles[key]}  ({len(items)} items, {human(total)})")
        for i in items[:limit]:
            rel = os.path.relpath(i["path"], root)
            age = int((time.time() - i["last_active"]) / 86400) if i["last_active"] else "?"
            print(f"  {human(i['size']):>10}  {rel}{os.sep if i['is_dir'] else ''}   [{i['reason']}, {age}d idle]")
        if len(items) > limit:
            print(f"  ... and {len(items) - limit} more (use --limit or --json)")
    safe = sum(f["size"] for f in findings if f["risk"] == "safe")
    review = sum(f["size"] for f in findings if f["risk"] == "review")
    print(f"\nReclaimable: {human(safe)} safe + {human(review)} needing review")


# ---------------------------------------------------------------- commands
def cmd_scan(a):
    root = os.path.abspath(a.path)
    findings = scan(root, a.older_than, not a.deps_only)
    if a.json:
        print(json.dumps({"root": root, "findings": findings}, indent=2))
    else:
        print(f"Scanned {root}")
        print_report(findings, root, a.limit)


def cmd_clean(a):
    root = os.path.abspath(a.path)
    if is_dangerous_root(root) and not a.force:
        sys.exit(f"Refusing to clean {root}: pick a projects folder or drive folder (or pass --force).")
    findings = scan(root, a.older_than, not a.deps_only)
    if a.paths:
        wanted = {os.path.abspath(p.strip()) for p in Path(a.paths).read_text().splitlines() if p.strip()}
        selected = [f for f in findings if f["path"] in wanted]
        ignored = wanted - {f["path"] for f in selected}
        for p in sorted(ignored):
            print(f"  skipped (not flagged by scanner): {p}")
    else:
        risks = {"safe", "review"} if a.include_review else {"safe"}
        selected = [f for f in findings if f["risk"] in risks]
    if a.category:
        selected = [f for f in selected if f["category"] == a.category]
    if not selected:
        print("Nothing selected to clean.")
        return
    total = sum(f["size"] for f in selected)
    verb = "Would clean" if not a.apply else "Cleaning"
    print(f"{verb} {len(selected)} items, {human(total)} under {root}")
    if not a.apply:
        for f in selected[:a.limit]:
            how = "delete" if (a.free_now and f["category"] == "deps" and f["risk"] == "safe") else "quarantine"
            print(f"  {how:10} {human(f['size']):>10}  {os.path.relpath(f['path'], root)}")
        print("\nDry run only. Re-run with --apply to do it.")
        return

    session = time.strftime("%Y%m%d-%H%M%S")
    trash = Path(root) / TRASH_NAME / session
    manifest = {"session": session, "root": root, "trash": str(trash), "created": time.time(),
                "purged": False, "items": []}
    freed_now = 0
    for f in selected:
        src = Path(f["path"])
        if not src.exists():
            continue
        try:
            if a.free_now and f["category"] == "deps" and f["risk"] == "safe":
                rmtree(str(src)) if f["is_dir"] else src.unlink()
                manifest["items"].append({**f, "action": "deleted"})
                freed_now += f["size"]
            else:
                dest = trash / os.path.relpath(src, root)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dest))
                manifest["items"].append({**f, "action": "quarantined", "stored": str(dest)})
        except OSError as exc:
            print(f"  ! could not process {src}: {exc}")
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    (SESSIONS_DIR / f"{session}.json").write_text(json.dumps(manifest, indent=2))
    if trash.exists():
        (trash / "manifest.json").write_text(json.dumps(manifest, indent=2))
    q = [i for i in manifest["items"] if i["action"] == "quarantined"]
    print(f"Done. Session {session}")
    if freed_now:
        print(f"  deleted (regenerable): {human(freed_now)} freed now")
    if q:
        print(f"  quarantined: {len(q)} items, {human(sum(i['size'] for i in q))} in {trash}")
        print(f"  undo:        python cleanup.py restore {session}")
        print(f"  free space:  python cleanup.py purge --older-than 0   (or wait and purge after 7 days)")


def load_sessions():
    if not SESSIONS_DIR.is_dir():
        return []
    out = []
    for p in sorted(SESSIONS_DIR.glob("*.json")):
        try:
            out.append((p, json.loads(p.read_text())))
        except (OSError, ValueError):
            pass
    return out


def cmd_list(a):
    sessions = load_sessions()
    if not sessions:
        print("No cleanup sessions yet.")
    for _, m in sessions:
        q = [i for i in m["items"] if i["action"] == "quarantined"]
        state = "purged" if m.get("purged") else ("restored" if m.get("restored") else "restorable")
        print(f"{m['session']}  {state:10}  {len(m['items'])} items  "
              f"{human(sum(i['size'] for i in q))} quarantined  {m['root']}")


def cmd_restore(a):
    path = SESSIONS_DIR / f"{a.session}.json"
    if not path.exists():
        sys.exit(f"No session {a.session}. See: cleanup.py list")
    m = json.loads(path.read_text())
    if m.get("purged"):
        sys.exit("That session was already purged; its files are gone.")
    restored = 0
    for i in m["items"]:
        if i["action"] != "quarantined":
            if i["action"] == "deleted":
                print(f"  regenerate yourself (was deleted): {i['path']}")
            continue
        src, dst = Path(i["stored"]), Path(i["path"])
        if dst.exists():
            print(f"  skipped, something already exists at {dst}")
        elif src.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
            restored += 1
    m["restored"] = True
    path.write_text(json.dumps(m, indent=2))
    trash = Path(m["trash"])
    if trash.exists():
        leftovers = [p for p in trash.rglob("*") if p.is_file() and p.name != "manifest.json"]
        if not leftovers:
            rmtree(str(trash))
    print(f"Restored {restored} items from session {a.session}.")


def cmd_purge(a):
    cutoff = time.time() - a.older_than * 86400
    freed = 0
    for p, m in load_sessions():
        if m.get("purged") or m.get("restored") or m["created"] > cutoff:
            continue
        size = sum(i["size"] for i in m["items"] if i["action"] == "quarantined")
        if not a.apply:
            print(f"  would purge {m['session']}: {human(size)} in {m['trash']}")
            continue
        if Path(m["trash"]).exists():
            rmtree(m["trash"])
        parent = Path(m["trash"]).parent
        if parent.name == TRASH_NAME and parent.exists() and not any(parent.iterdir()):
            parent.rmdir()
        m["purged"] = True
        p.write_text(json.dumps(m, indent=2))
        freed += size
    if a.apply:
        print(f"Purged. Freed {human(freed)}.")
    else:
        print("Dry run only. Re-run with --apply to delete these permanently.")


def cmd_caches(a):
    report = global_caches()
    if a.json:
        print(json.dumps(report, indent=2))
        return
    if not report:
        print("No known global caches found.")
        return
    print("Global caches (report only - clean them with each tool's own command):\n")
    for r in report:
        size = human(r["size"]) if r["size"] is not None else "see below"
        print(f"  {size:>10}  {r['name']}\n              {r['path']}\n              clean: {r['command']}")
        if r.get("detail"):
            print("              " + r["detail"].replace("\n", "\n              "))
    total = sum(r["size"] or 0 for r in report)
    print(f"\nTotal in global caches: {human(total)}")


def main():
    p = argparse.ArgumentParser(prog="cleanup.py", description="Safely clean up after AI-assisted development.")
    p.add_argument("--version", action="version", version=VERSION)
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp):
        sp.add_argument("path", nargs="?", default=".", help="project, projects folder or drive to scan")
        sp.add_argument("--older-than", type=int, default=0, metavar="DAYS",
                        help="only projects/files idle for at least DAYS")
        sp.add_argument("--deps-only", action="store_true", help="skip leftover-file detection")
        sp.add_argument("--limit", type=int, default=25, help="rows shown per group")

    s = sub.add_parser("scan", help="report what can be cleaned (changes nothing)")
    common(s)
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_scan)

    c = sub.add_parser("clean", help="quarantine flagged items (dry run unless --apply)")
    common(c)
    c.add_argument("--apply", action="store_true", help="actually do it")
    c.add_argument("--include-review", action="store_true", help="also take REVIEW items")
    c.add_argument("--paths", metavar="FILE", help="only these flagged paths, one per line")
    c.add_argument("--category", choices=["deps", "leftovers"])
    c.add_argument("--free-now", action="store_true",
                   help="delete SAFE dependency folders outright instead of quarantining them")
    c.add_argument("--force", action="store_true", help="allow a filesystem root as target")
    c.set_defaults(func=cmd_clean)

    sub.add_parser("list", help="list cleanup sessions").set_defaults(func=cmd_list)

    r = sub.add_parser("restore", help="undo a cleanup session")
    r.add_argument("session")
    r.set_defaults(func=cmd_restore)

    g = sub.add_parser("purge", help="permanently delete quarantined sessions")
    g.add_argument("--older-than", type=int, default=7, metavar="DAYS")
    g.add_argument("--apply", action="store_true")
    g.set_defaults(func=cmd_purge)

    k = sub.add_parser("caches", help="report global caches (models, package managers, docker)")
    k.add_argument("--json", action="store_true")
    k.set_defaults(func=cmd_caches)

    a = p.parse_args()
    a.func(a)


if __name__ == "__main__":
    main()
