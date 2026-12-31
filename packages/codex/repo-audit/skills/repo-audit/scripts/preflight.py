#!/usr/bin/env python3
"""Collect verified facts about a repository and the local toolchain as JSON.

Usage: preflight.py [repo-path] | preflight.py --mcpeval
Reads repository and toolchain facts, including the project-local `.repo-audit`
directory and its git-exclude status. Standard library only.
"""
import glob
from http.client import HTTPException
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone
from uuid import uuid4

MCPEVAL_NPM_PACKAGE = "@cavi-ai/mcp-eval"
MCPEVAL_LATEST_URL = f"https://registry.npmjs.org/{MCPEVAL_NPM_PACKAGE}/latest"
MCPEVAL_UPDATE_CMD = f"npm install --global {MCPEVAL_NPM_PACKAGE}@latest"
SEMVER = re.compile(
    r"(?<![\w.+-])v?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?![\w.+-])"
)
_UNSET = object()
AUDIT_RUN_TIMESTAMP_FORMAT = "%Y-%m-%dT%H%M%S.%fZ"
IGNORED_DIRS = frozenset({
    ".git",
    "node_modules",
    ".worktrees",
    ".tmp",
    ".quarantine",
    "__pycache__",
    "dist",
    "build",
    ".venv",
})
VITEST_CONFIGS = (
    "vitest.config.ts",
    "vitest.config.js",
    "vitest.config.mts",
    "vitest.config.mjs",
    "vitest.config.cjs",
)


def run(cmd, cwd=None, timeout=30):
    try:
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, "", str(e)


def version_tuple(text):
    match = SEMVER.search(text or "")
    if not match:
        return None
    major, minor, patch, prerelease = match.groups()
    identifiers = prerelease.split(".") if prerelease else []
    if any(part.isdigit() and part.startswith("0") and len(part) > 1 for part in identifiers):
        return None
    # A stable release sorts after its prereleases, and numeric identifiers sort first.
    precedence = tuple((0, int(part)) if part.isdigit() else (1, part) for part in identifiers)
    return (int(major), int(minor), int(patch), prerelease is None, precedence)


def all_on_path(name):
    seen, out = set(), []
    for d in os.environ.get("PATH", "").split(os.pathsep):
        p = os.path.join(d, name)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            real = os.path.realpath(p)
            if real not in seen:
                seen.add(real)
                out.append(p)
    return out


def git(repo, *args):
    code, out, _ = run(["git", "-C", repo, *args])
    return out if code == 0 else None


def parse_remote_name(url):
    if not url:
        return None
    u = re.split(r"[?#]", url.strip(), maxsplit=1)[0]
    m = re.match(r"^(?:https?|ssh|git)://(?:[^/@]+@)?[^/:]+(?::\d+)?/(.+)$", u)
    if not m and "://" not in u:
        m = re.match(r"^(?:[^/@:\s]+@)?[A-Za-z0-9._-]{2,}:(.+)$", u)
    if not m:
        return None
    path = m.group(1).strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    parts = [p for p in path.split("/") if p]
    if len(parts) == 2 and all(p not in (".", "..") for p in parts):
        return f"{parts[0]}/{parts[1]}"
    return None


def repo_facts(path):
    root = git(path, "rev-parse", "--show-toplevel")
    if not root:
        return None
    default = git(root, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    facts = {
        "root": root,
        "head": git(root, "rev-parse", "HEAD"),
        "branch": git(root, "branch", "--show-current"),
        "default_branch": default.split("/", 1)[1] if default else None,
        "dirty": bool(git(root, "status", "--porcelain")),
        "remotes": (git(root, "remote") or "").splitlines(),
        "name": None, "owned": None, "is_fork": None, "parent": None, "permission": None,
    }
    if shutil.which("gh"):
        code, out, _ = run(["gh", "repo", "view", "--json",
                            "nameWithOwner,viewerPermission,isFork,parent,defaultBranchRef"], cwd=root)
        if code == 0:
            try:
                d = json.loads(out)
            except ValueError:
                d = None
            if isinstance(d, dict):
                perm = d.get("viewerPermission")
                parent = d.get("parent") or None
                facts.update({
                    "name": d.get("nameWithOwner"),
                    "permission": perm,
                    "is_fork": d.get("isFork"),
                    "parent": (parent.get("owner", {}).get("login", "") + "/" + parent.get("name", "")) if parent else None,
                    "default_branch": (d.get("defaultBranchRef") or {}).get("name") or facts["default_branch"],
                })
                # Ours: we can push and it is not a fork of someone else's project.
                facts["owned"] = perm in ("ADMIN", "MAINTAIN", "WRITE") and not d.get("isFork")
    if not facts["name"]:
        facts["name"] = parse_remote_name(git(root, "remote", "get-url", "origin"))
    if not facts["default_branch"]:
        for candidate in ("main", "master"):
            if git(root, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{candidate}"):
                facts["default_branch"] = candidate
                break
    default_branch = facts["default_branch"]
    if default_branch and facts["branch"] != default_branch and facts["head"]:
        base_ref = None
        for candidate in (f"refs/remotes/origin/{default_branch}", f"refs/heads/{default_branch}"):
            if git(root, "rev-parse", "--verify", "--quiet", candidate):
                base_ref = candidate
                break
        if base_ref:
            counts = git(root, "rev-list", "--left-right", "--count", f"{base_ref}...HEAD")
            if counts:
                parts = counts.split()
                if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                    facts["behind_default_branch"] = int(parts[0])
                    facts["ahead_default_branch"] = int(parts[1])
    return facts


def graph_facts(root):
    exe = shutil.which("code-review-graph")
    if not exe:
        return {"installed": False, "action": "unavailable"}
    _, ver, _ = run([exe, "--version"])
    code, out, _ = run([exe, "status", "--json", "--repo", root], timeout=60)
    info = {"installed": True, "version": ver, "status": None, "action": "build"}
    if code != 0 or not out:
        return info
    try:
        st = json.loads(out.splitlines()[-1])
    except ValueError:
        return info
    info["status"] = st
    built, cur = st.get("built_at_commit"), st.get("current_sha")
    if not st.get("nodes"):
        info["action"] = "build"
    elif built == cur:
        info["action"] = "update" if git(root, "status", "--porcelain") else "fresh"
    else:
        anc, _, _ = run(["git", "-C", root, "merge-base", "--is-ancestor", built or "", cur or ""])
        same_branch = st.get("built_on_branch") == st.get("current_branch")
        info["action"] = "update" if (anc == 0 and same_branch) else "build"
        info["update_base"] = built if info["action"] == "update" else None
    return info


def latest_mcpeval_version(timeout=5):
    """Resolve the latest published mcpeval version from npm, or None when unavailable."""
    req = urllib.request.Request(MCPEVAL_LATEST_URL, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (OSError, ValueError, HTTPException):
        return None
    ver = data.get("version") if isinstance(data, dict) else None
    if isinstance(ver, str) and version_tuple(ver):
        return ver
    return None


def mcpeval_facts(latest=_UNSET):
    paths = all_on_path("mcpeval")
    skip_version_check = latest is None or (
        latest is _UNSET and os.environ.get("REPO_AUDIT_SKIP_VERSION_CHECK") == "1"
    )
    if latest is _UNSET:
        latest = latest_mcpeval_version() if paths and not skip_version_check else None
    if not paths:
        return {
            "installed": False,
            "ok": False,
            "latest": latest,
            "update_available": None,
            "update_command": MCPEVAL_UPDATE_CMD,
        }
    copies = []
    for p in paths:
        _, out, _ = run([p, "--version"])
        copies.append({"path": p, "version": out})
    first = version_tuple(copies[0]["version"])
    latest_tuple = version_tuple(latest)
    update_available = (first < latest_tuple) if (latest_tuple and first) else None
    ok = bool(first) and (skip_version_check or update_available is False)
    floor = latest_tuple or first
    stale_copies = []
    for copy in copies[1:]:
        version = version_tuple(copy["version"])
        if not (floor and version and version >= floor):
            stale_copies.append(copy)
    return {
        "installed": True,
        "active": copies[0],
        "ok": ok,
        "latest": latest,
        "update_available": update_available,
        "update_command": MCPEVAL_UPDATE_CMD,
        "stale_copies": stale_copies,
    }


def scan_dirs(root, max_depth=2):
    found = []
    for dirpath, dirnames, _ in os.walk(root):
        rel = os.path.relpath(dirpath, root)
        if rel == ".":
            rel, depth = "", 0
        else:
            rel = rel.replace(os.sep, "/")
            depth = rel.count("/") + 1
        found.append((depth, rel, dirpath))
        if depth >= max_depth:
            dirnames[:] = []
        else:
            dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS)
    found.sort(key=lambda item: (item[0], item[1]))
    return [(rel, dirpath) for _, rel, dirpath in found]


def _is_regular_file(path):
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def _has_unittest_files(directory):
    try:
        names = os.listdir(directory)
    except OSError:
        return False
    return any(
        name.startswith("test_") and name.endswith(".py") and _is_regular_file(os.path.join(directory, name))
        for name in names
    )


def stack_facts(root):
    stacks, cmds = [], {}
    unittest_parent = None

    def add_stack(name):
        if name not in stacks:
            stacks.append(name)

    for rel, d in scan_dirs(root, max_depth=2):
        has = lambda f, _d=d: _is_regular_file(os.path.join(_d, f))
        prefix = f"cd {shlex.quote('./' + rel)} && " if rel else ""
        if has("Cargo.toml"):
            add_stack("rust")
            cmds.setdefault("build", f"{prefix}cargo build --all-targets")
            cmds.setdefault("test", f"{prefix}cargo test --all-targets")
            cmds.setdefault("lint", f"{prefix}cargo clippy --all-targets -- -D warnings")
            cmds.setdefault("fmt", f"{prefix}cargo fmt -- --check")
        if has("package.json"):
            add_stack("node")
            try:
                with open(os.path.join(d, "package.json"), encoding="utf-8", errors="ignore") as f:
                    pkg = json.load(f)
            except (OSError, ValueError):
                pkg = {}
            if not isinstance(pkg, dict):
                pkg = {}
            scripts = pkg.get("scripts") if isinstance(pkg.get("scripts"), dict) else {}
            deps = set()
            for dep_key in ("dependencies", "devDependencies", "peerDependencies"):
                section = pkg.get(dep_key)
                if isinstance(section, dict):
                    deps.update(section.keys())
            if "typescript" in deps:
                add_stack("typescript")
            if "vitest" in deps or any("vitest" in str(v) for v in scripts.values()):
                add_stack("vitest")
            has_lock = lambda f, _has=has, _rel=rel: _has(f) or (bool(_rel) and _is_regular_file(os.path.join(root, f)))
            pm = (
                "pnpm" if has_lock("pnpm-lock.yaml")
                else "yarn" if has_lock("yarn.lock")
                else "bun" if (has_lock("bun.lockb") or has_lock("bun.lock"))
                else "npm"
            )
            for k in ("build", "test", "lint", "typecheck", "format"):
                if k in scripts:
                    cmds.setdefault(k, f"{prefix}{pm} run {k}")
        if has("tsconfig.json"):
            add_stack("typescript")
        if any(has(cfg) for cfg in VITEST_CONFIGS):
            add_stack("vitest")
        if has("pyproject.toml") or has("setup.py") or has("requirements.txt"):
            add_stack("python")
            cmds.setdefault("test", f"{prefix}pytest")
        parent, _, name = rel.rpartition("/")
        if name == "tests" and "python" not in stacks and _has_unittest_files(d):
            add_stack("python")
            unittest_parent = parent
        if has("go.mod"):
            add_stack("go")
            cmds.setdefault("build", f"{prefix}go build ./...")
            cmds.setdefault("test", f"{prefix}go test ./...")
            cmds.setdefault("lint", f"{prefix}go vet ./...")
    if unittest_parent is not None and "test" not in cmds:
        unit_prefix = f"cd {shlex.quote('./' + unittest_parent)} && " if unittest_parent else ""
        cmds["test"] = f"{unit_prefix}python3 -m unittest discover -s tests -p 'test_*.py'"
    return {"stacks": stacks, "suggested_commands": cmds,
            "note": "suggested from manifests; for execution only, narrowed to the changed code. The audit runs none of them"}


def agentic_hints(root):
    hints = []
    probes = {
        "package.json": r"@modelcontextprotocol|claude-agent-sdk|@anthropic-ai/sdk|openai",
        "Cargo.toml": r"\brmcp\b|\bmcp\b",
        "pyproject.toml": r"\bmcp\b|fastmcp|claude-agent-sdk|anthropic|openai|langgraph",
        "requirements.txt": r"\bmcp\b|fastmcp|anthropic|openai|langgraph",
    }
    for rel, d in scan_dirs(root, max_depth=2):
        rel_file = lambda f, _rel=rel: f"{_rel}/{f}" if _rel else f
        for f, rx in probes.items():
            p = os.path.join(d, f)
            if _is_regular_file(p):
                try:
                    with open(p, encoding="utf-8", errors="ignore") as handle:
                        m = sorted(set(re.findall(rx, handle.read())))
                except OSError:
                    m = []
                if m:
                    hints.append({"file": rel_file(f), "matches": m})
        for f in ("mcp-eval.manifest.json", "mcp.json", ".mcp.json", "SKILL.md"):
            if _is_regular_file(os.path.join(d, f)):
                hints.append({"file": rel_file(f), "matches": ["present"]})
        manifest_path = os.path.join(d, "plugin.json")
        if _is_regular_file(manifest_path):
            try:
                with open(manifest_path, encoding="utf-8") as handle:
                    manifest = json.load(handle)
            except (OSError, ValueError):
                continue
            if isinstance(manifest, dict) and isinstance(manifest.get("name"), str):
                capabilities = [key for key in ("commands", "hooks", "mcpServers", "skills") if manifest.get(key)]
                if capabilities:
                    hints.append({"file": rel_file("plugin.json"), "matches": capabilities})
    return {"hints": hints, "note": "hints only; confirm the surface in code before scoring"}


def audit_dir(repo):
    """Project-local home of this repo's audits: <repo>/.repo-audit by default.
    REPO_AUDIT_DIR may name a relative or in-repo path; a path outside the
    checkout falls back to the default. Never dumps files at the repo root."""
    root = os.path.realpath(repo["root"])
    root_prefix = root if root.endswith(os.sep) else root + os.sep
    default = os.path.join(root, ".repo-audit")
    override = (os.environ.get("REPO_AUDIT_DIR") or "").strip()
    if not override:
        return default

    expanded = os.path.expanduser(override)
    if not os.path.isabs(expanded):
        candidate = os.path.abspath(os.path.join(root, expanded))
    else:
        candidate = os.path.abspath(expanded)

    real = os.path.realpath(candidate)
    if real != root and real.startswith(root_prefix):
        return real
    return default


def audit_dir_exclude_info(root, target_audit_dir):
    """Read-only check of info/exclude path and whether target_audit_dir is ignored."""
    rc, exclude_path, _ = run(["git", "-C", root, "rev-parse", "--path-format=absolute", "--git-path", "info/exclude"])
    exclude_path = exclude_path.strip() if rc == 0 and exclude_path.strip() else None
    real_root = os.path.realpath(root)
    real_target = os.path.realpath(target_audit_dir)
    rel_target = None
    if real_target.startswith(real_root + os.sep):
        rel_target = os.path.relpath(real_target, real_root).replace(os.sep, "/")
    local = bool(rel_target and rel_target.split("/")[0].lower() != ".git"
                 and not any(char in rel_target for char in "\r\n"))
    pattern = None
    excluded = False
    if local:
        tracked_rc, tracked, _ = run(["git", "-C", root, "ls-files", "-z", "--", f":(literal){rel_target}"])
        if tracked_rc == 0 and not tracked:
            escaped = re.sub(r"([\\*?\[\] ])", r"\\\1", rel_target)
            pattern = f"/{escaped}/"
            check_rc, _, _ = run(["git", "-C", root, "check-ignore", "-q", "--", f"./{rel_target}/"])
            excluded = check_rc == 0
    return {
        "git_exclude_path": exclude_path,
        "audit_dir_exclude_pattern": pattern,
        "audit_dir_excluded": excluded,
    }


def agent_sessions_facts():
    """The agent-sessions CLI and its version, when installed."""
    path = shutil.which("agent-sessions")
    return {"installed": bool(path), "version": run([path, "--version"])[1] if path else None}


def previous_audit(base):
    def sort_key(path):
        run_name = os.path.basename(os.path.dirname(path))
        try:
            if "T" in run_name:
                stamp, _ = run_name.rsplit("-", 1)
                started = datetime.strptime(stamp, AUDIT_RUN_TIMESTAMP_FORMAT).replace(tzinfo=timezone.utc)
            else:
                # Legacy names only record the local date. Use its start for comparisons.
                started = datetime.strptime(run_name, "%Y-%m-%d")
            return started.timestamp(), run_name
        except (ValueError, OverflowError, OSError):
            return float("-inf"), run_name

    found = glob.iglob(os.path.join(glob.escape(base), "*", "audit.json"))
    return max(found, key=sort_key, default=None)


def main():
    if sys.argv[1:] == ["--mcpeval"]:
        print(json.dumps(mcpeval_facts(), indent=2))
        return 0

    path = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
    repo = repo_facts(path)
    if not repo:
        print(json.dumps({"error": f"not a git repository: {path}"}))
        return 2
    root = repo["root"]
    target_audit_dir = audit_dir(repo)
    exclude_info = audit_dir_exclude_info(root, target_audit_dir)
    stamp = datetime.now(timezone.utc).strftime(AUDIT_RUN_TIMESTAMP_FORMAT)
    run_name = f"{stamp}-{uuid4().hex[:8]}"
    out = {
        "repo": repo,
        "graph": graph_facts(root),
        "agent_sessions": agent_sessions_facts(),
        "gh": {"installed": bool(shutil.which("gh"))},
        "stack": stack_facts(root),
        "agentic": agentic_hints(root),
        "audit_dir": target_audit_dir,
        "audit_run_dir": os.path.join(target_audit_dir, run_name),
        **exclude_info,
        "previous_audit": previous_audit(target_audit_dir) if exclude_info["audit_dir_excluded"] else None,
    }
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
