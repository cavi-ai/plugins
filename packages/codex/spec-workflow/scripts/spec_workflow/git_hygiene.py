"""Shared Git hygiene, porcelain parsing, base-ref resolution, and local-state helpers."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from .io_lock import dedupe_preserve_order

LOCAL_STATE_DIR_NAMES = frozenset({"tmp", "state", "cache"})

LOCAL_SCRATCH_DIRS = (
    ".specs",
    ".repo-audit",
    ".tmp",
    ".quarantine",
    ".code-review-graph",
    ".worktrees",
)

FORBIDDEN_GIT_PREFIXES = tuple(f"{name}/" for name in LOCAL_SCRATCH_DIRS)

EXEMPT_UNTRACKED_GIT_PREFIXES = FORBIDDEN_GIT_PREFIXES


def is_local_state_path(rel_path: str) -> bool:
    """Recognize generated state under hidden repository-root directories."""
    parts = rel_path.split("/")
    return len(parts) >= 2 and parts[0].startswith(".") and parts[1] in LOCAL_STATE_DIR_NAMES


def git_head_sha(repo_root: Path) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        if proc.returncode == 0:
            sha = proc.stdout.strip()
            return sha or None
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def is_git_repo(repo_root: Path) -> bool:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        return proc.returncode == 0 and proc.stdout.strip().lower() == "true"
    except (OSError, subprocess.SubprocessError):
        return False


def resolve_git_base_ref(repo_root: Path) -> str | None:
    head_proc = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", "HEAD^{commit}", "--"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=5,
    )
    if head_proc.returncode != 0 or not head_proc.stdout.strip():
        return None
    head_sha = head_proc.stdout.strip()

    branch_proc = subprocess.run(
        ["git", "symbolic-ref", "--quiet", "--short", "HEAD"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=5,
    )
    current_branch = (branch_proc.stdout.strip() or None) if branch_proc.returncode == 0 else None

    raw_candidates: list[str] = []
    origin_head_proc = subprocess.run(
        ["git", "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=5,
    )
    if origin_head_proc.returncode == 0:
        origin_ref = origin_head_proc.stdout.strip()
        if origin_ref.startswith("refs/remotes/"):
            raw_candidates.append(origin_ref)
    raw_candidates.extend(
        [
            "refs/remotes/origin/main",
            "refs/remotes/origin/master",
            "refs/heads/main",
            "refs/heads/master",
        ]
    )
    candidates = dedupe_preserve_order(raw_candidates)

    for candidate in candidates:
        is_remote = candidate.startswith("refs/remotes/")
        if is_remote:
            if current_branch not in (None, "main", "master") and candidate == f"refs/remotes/origin/{current_branch}":
                continue
        elif candidate.startswith("refs/heads/"):
            local_name = candidate.removeprefix("refs/heads/")
            if current_branch == local_name:
                continue

        cand_proc = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", f"{candidate}^{{commit}}", "--"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=5,
        )
        if cand_proc.returncode != 0 or not cand_proc.stdout.strip():
            continue
        candidate_sha = cand_proc.stdout.strip()

        if candidate_sha == head_sha and (
            current_branch is None
            or (current_branch in ("main", "master") and candidate == f"refs/remotes/origin/{current_branch}")
        ):
            continue

        mb_proc = subprocess.run(
            ["git", "merge-base", candidate_sha, head_sha],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=5,
        )
        if mb_proc.returncode == 0 and mb_proc.stdout.strip():
            return mb_proc.stdout.strip()

    return None


def _canonicalize_git_rel_path(rel_path: str) -> str:
    raw = rel_path.replace("\\", "/")
    segments = [seg for seg in raw.split("/") if seg and seg != "."]
    return "/".join(segments)


def _is_forbidden_git_path(rel_path: str) -> bool:
    normalized = _canonicalize_git_rel_path(rel_path)
    if not normalized:
        return False
    if is_local_state_path(normalized):
        return True
    for prefix in FORBIDDEN_GIT_PREFIXES:
        if normalized == prefix.rstrip("/") or normalized.startswith(prefix):
            return True
    return False


def _is_exempt_untracked_git_path(rel_path: str) -> bool:
    raw = rel_path.replace("\\", "/")
    if raw.startswith("/"):
        return False
    normalized = _canonicalize_git_rel_path(raw)
    if not normalized or ".." in normalized.split("/"):
        return False
    if is_local_state_path(normalized):
        return True
    for prefix in EXEMPT_UNTRACKED_GIT_PREFIXES:
        if normalized == prefix.rstrip("/") or normalized.startswith(prefix):
            return True
    return False


def split_nul_paths(raw: str) -> list[str]:
    return [part.replace("\\", "/") for part in raw.split("\0") if part != ""]


def parse_porcelain_z(raw: str) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    tokens = raw.split("\0")
    i = 0
    while i < len(tokens):
        entry = tokens[i]
        i += 1
        if len(entry) < 4 or entry[2] != " ":
            continue
        xy = entry[:2]
        path = entry[3:]
        entries.append((xy, path))
        if xy[0] in ("R", "C") or xy[1] in ("R", "C"):
            # Consume original path token for rename/copy entries.
            i += 1
    return entries


def working_tree_violations(repo_root: Path) -> list[str]:
    violations: list[str] = []
    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
            cwd=str(repo_root),
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        violations.append(f"git-error:status-failed:{type(exc).__name__}")
        return violations
    if proc.returncode != 0:
        violations.append(f"git-error:status-exit-{proc.returncode}")
        return violations

    for xy, raw_path in parse_porcelain_z(proc.stdout):
        normalized = raw_path.replace("\\", "/")
        if xy != "??":
            violations.append(f"{xy.strip() or xy}:{normalized}")
        elif not _is_exempt_untracked_git_path(normalized):
            violations.append(f"??:{normalized}")
    return violations
