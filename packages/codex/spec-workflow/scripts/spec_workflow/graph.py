"""Read-only code-review-graph SQLite adapter and Git context helpers."""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import sqlite3
import stat
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .io_lock import (
    DEFAULT_MAX_CONTEXT,
    dedupe_preserve_order,
    ensure_safe_path,
    relative_display,
)
from .parser import COMMON_BARE_SYMBOLS, _expand_scope_files, scopes_overlap

FALLBACK_PRUNE_DIRS = {
    ".git",
    "__pycache__",
    ".specs",
    ".repo-audit",
    ".tmp",
    ".quarantine",
    ".code-review-graph",
    ".worktrees",
    ".venv",
    "node_modules",
    ".pytest_cache",
}


def is_local_state_path(rel_path: str) -> bool:
    """Recognize generated state under hidden repository-root directories."""
    parts = rel_path.split("/")
    return len(parts) >= 2 and parts[0].startswith(".") and parts[1] in {"tmp", "state", "cache"}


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


def git_commit_is_ancestor(repo_root: Path, commit: object, head: str) -> bool:
    if not isinstance(commit, str) or len(commit) != len(head) or not re.fullmatch(r"[0-9a-f]+", commit):
        return False
    if commit == head:
        return True
    try:
        proc = subprocess.run(
            ["git", "merge-base", "--is-ancestor", commit, head],
            cwd=str(repo_root),
            capture_output=True,
            check=False,
            timeout=5,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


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


def _resolve_git_common_root(repo_root: Path) -> Path | None:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    raw_common = proc.stdout.strip()
    if not raw_common:
        return None
    common_path = Path(raw_common)
    if not common_path.is_absolute():
        common_path = repo_root / common_path
    if common_path.is_symlink():
        raise SystemExit(f"git common directory is a symbolic link: {common_path}")
    if common_path.is_absolute() and common_path.parent.is_symlink():
        raise SystemExit(f"git common root is a symbolic link: {common_path.parent}")
    resolved_common = common_path.resolve()
    if resolved_common.name != ".git" or not resolved_common.is_dir():
        return None
    return resolved_common.parent


_HEX_CHARS = frozenset("0123456789abcdef")


def _shas_match(sha_a: str | None, sha_b: str | None) -> bool:
    a = (sha_a or "").strip().lower()
    b = (sha_b or "").strip().lower()
    if not a or not b:
        return False
    if a == b:
        return True
    if len(a) < 7 or len(b) < 7:
        return False
    if not (set(a) <= _HEX_CHARS and set(b) <= _HEX_CHARS):
        return False
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    return longer.startswith(shorter)


def _is_ignored_staleness_path(rel_path: str) -> bool:
    if not rel_path:
        return True
    parts = [part for part in rel_path.replace("\\", "/").split("/") if part]
    if not parts:
        return True
    if is_local_state_path("/".join(parts)):
        return True
    for part in parts:
        if part in FALLBACK_PRUNE_DIRS or part.startswith(".code-review-graph"):
            return True
    return False


def _dirty_git_files(repo_root: Path) -> set[str] | None:
    try:
        proc = subprocess.run(
            ["git", "diff", "--no-renames", "--name-only", "--relative", "-z", "HEAD"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return {
        entry.strip().replace("\\", "/")
        for entry in proc.stdout.split("\x00")
        if entry.strip()
    }


def _dirty_git_status(repo_root: Path) -> tuple[set[str], set[str], set[str]] | None:
    tracked_dirty = _dirty_git_files(repo_root)
    if tracked_dirty is None:
        return None
    untracked_files: set[str] = set()
    untracked_dirs: set[str] = set()
    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain=v1", "-z", "--untracked-files=normal"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    tokens = proc.stdout.split("\x00")
    idx = 0
    while idx < len(tokens):
        entry = tokens[idx]
        idx += 1
        if len(entry) < 4 or entry[2] != " ":
            continue
        code = entry[:2]
        raw_path = entry[3:].replace("\\", "/").strip()
        if code[0] in ("R", "C") or code[1] in ("R", "C"):
            # Consume original path token for rename/copy entries.
            idx += 1
        if code != "??" or not raw_path:
            continue
        if raw_path.endswith("/"):
            untracked_dirs.add(raw_path)
        else:
            untracked_files.add(raw_path)
    return tracked_dirty, untracked_files, untracked_dirs


def _resolve_git_base_ref(repo_root: Path) -> str | None:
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


def compute_spec_hash(repo_root: Path, feature_dir: Path, specs: list[dict[str, Any]]) -> str:
    hasher = hashlib.sha256()
    for spec in sorted(specs, key=lambda item: item.get("relative_path", item.get("path", ""))):
        rel = spec.get("relative_path") or spec.get("path", "")
        spec_path = ensure_safe_path(feature_dir, repo_root / spec["path"], "spec file")
        hasher.update(rel.encode("utf-8"))
        hasher.update(b"\0")
        if spec_path.is_file():
            hasher.update(spec_path.read_bytes())
        hasher.update(b"\0")
    return hasher.hexdigest()


def _normalize_graph_path(
    raw_path: str | None,
    repo_root: Path,
    db_repo_root: str | None = None,
    common_root: Path | None = None,
) -> str | None:
    if not raw_path:
        return None
    normalized = raw_path.replace("\\", "/").strip()
    if not normalized or "\x00" in normalized:
        return None
    raw_prefixes: list[str] = []

    def _add_prefix(candidate: str | Path | None) -> None:
        if candidate is None:
            return
        raw_text = str(candidate).strip()
        if not raw_text:
            return
        raw_str = raw_text.replace("\\", "/").rstrip("/")
        if not raw_str:
            return
        raw_prefixes.append(raw_str + "/")
        try:
            resolved_str = str(Path(raw_text).resolve()).replace("\\", "/").rstrip("/")
            if resolved_str:
                raw_prefixes.append(resolved_str + "/")
        except OSError:
            pass

    _add_prefix(repo_root)
    _add_prefix(db_repo_root)
    _add_prefix(common_root)
    # Strip longest prefix first so nested worktrees (e.g. <repo>/.worktrees/<name>)
    # normalize against the worktree root before the enclosing common repo root.
    prefixes = sorted(dedupe_preserve_order(raw_prefixes), key=len, reverse=True)
    for prefix in prefixes:
        if normalized.startswith(prefix):
            normalized = normalized[len(prefix):]
            break
    else:
        if normalized.startswith("/"):
            return None
    while normalized.startswith("./"):
        normalized = normalized[2:]
    if not normalized:
        return None
    parts = [part for part in normalized.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        return None
    return "/".join(parts)


def _validate_max_context(max_context: int) -> int:
    if isinstance(max_context, bool) or not isinstance(max_context, int) or max_context < 0:
        raise SystemExit(f"Invalid --max-context value '{max_context}'. Expected an integer >= 0.")
    return max_context


def _is_contained_context_path(repo_root: Path, rel_path: str) -> bool:
    if not rel_path or "\x00" in rel_path:
        return False
    normalized = rel_path.replace("\\", "/").strip()
    if not normalized or normalized.startswith("/"):
        return False
    parts = [part for part in normalized.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        return False
    candidate = repo_root.joinpath(*parts)
    try:
        ensure_safe_path(repo_root, candidate, "read-only context")
    except SystemExit:
        return False
    return True


def _bound_read_only_context(
    repo_root: Path,
    candidates: list[str],
    max_context: int = DEFAULT_MAX_CONTEXT,
) -> tuple[list[str], int]:
    limit = _validate_max_context(max_context)
    safe_sorted = sorted(
        dedupe_preserve_order(
            [item for item in candidates if _is_contained_context_path(repo_root, item)]
        )
    )
    bounded = safe_sorted[:limit]
    truncated = max(0, len(safe_sorted) - len(bounded))
    return bounded, truncated


class GraphAdapter:
    """Read-only adapter for .code-review-graph/graph.db with git worktree fallback."""

    def __init__(self, repo_root: Path, *, use_graph: bool = True) -> None:
        self.repo_root = repo_root
        self.use_graph = use_graph
        self._insights: dict[str, Any] | None = None

    def _empty_insights(self) -> dict[str, Any]:
        return {
            "available": False,
            "db_path": None,
            "stale": None,
            "graph_head_sha": None,
            "repo_head_sha": git_head_sha(self.repo_root),
            "error": None,
            "imports": {},
            "imported_by": {},
            "calls": {},
            "called_by": {},
            "tested_by": {},
            "test_files": set(),
            "indexed_files": set(),
        }

    @staticmethod
    def _validate_graph_candidate(root: Path, label: str = "graph database") -> Path | None:
        graph_dir = root / ".code-review-graph"
        db_path = graph_dir / "graph.db"
        if graph_dir.is_symlink():
            ensure_safe_path(root, graph_dir, label)
        if not graph_dir.exists():
            return None
        if db_path.is_symlink():
            ensure_safe_path(root, db_path, label)
        if not db_path.exists():
            return None
        safe_db = ensure_safe_path(root, db_path, label)
        if not safe_db.is_file():
            return None
        return safe_db

    def _resolve_db_path(self) -> tuple[Path | None, Path | None]:
        local_db = self._validate_graph_candidate(self.repo_root, "graph database")
        if local_db is not None:
            return local_db, self.repo_root.resolve()
        common_root = _resolve_git_common_root(self.repo_root)
        if common_root is not None and common_root.resolve() != self.repo_root.resolve():
            common_db = self._validate_graph_candidate(common_root, "worktree common graph database")
            if common_db is not None:
                return common_db, common_root.resolve()
        return None, None

    def _is_source_mtime_stale(
        self,
        db_path: Path,
        indexed_files: set[str],
        repo_head: str | None = None,
        indexed_hashes: dict[str, str] | None = None,
    ) -> bool:
        try:
            db_mtime = db_path.stat().st_mtime
        except OSError:
            return False
        wal_path = db_path.parent / f"{db_path.name}-wal"
        try:
            if not wal_path.is_symlink():
                wal_stat = os.lstat(wal_path)
                if stat.S_ISREG(wal_stat.st_mode) and wal_path.resolve().parent == db_path.parent.resolve():
                    db_mtime = max(db_mtime, wal_stat.st_mtime)
        except OSError:
            pass
        active_indexed = {fp for fp in indexed_files if not _is_ignored_staleness_path(fp)}
        if not active_indexed:
            return False
        check_files: set[str] = active_indexed
        dirty_tracked: set[str] | None = None
        if repo_head:
            status_entries = _dirty_git_status(self.repo_root)
            if status_entries is not None:
                dirty_tracked, untracked_files, untracked_dirs = status_entries
                matched_untracked = {
                    fp
                    for fp in active_indexed
                    if fp in untracked_files
                    or any(fp.startswith(prefix) for prefix in untracked_dirs)
                }
                check_files = (active_indexed & dirty_tracked) | matched_untracked
        hashes = indexed_hashes or {}
        for rel_fp in check_files:
            if not _is_contained_context_path(self.repo_root, rel_fp):
                continue
            candidate = self.repo_root / rel_fp
            try:
                if not candidate.is_file():
                    if dirty_tracked is not None and rel_fp in dirty_tracked:
                        return True
                    continue
                expected_hash = hashes.get(rel_fp)
                if expected_hash:
                    if hashlib.sha256(candidate.read_bytes()).hexdigest() != expected_hash:
                        return True
                    continue
                if candidate.stat().st_mtime > db_mtime + 1e-6:
                    return True
            except OSError:
                continue
        return False

    def _matches_indexed_files(self, indexed_files: set[str], indexed_hashes: dict[str, str]) -> bool:
        # A shared HEAD cannot establish which worktree contents were indexed.
        active_indexed = {fp for fp in indexed_files if not _is_ignored_staleness_path(fp)}
        active_hashes = {fp: digest for fp, digest in indexed_hashes.items() if fp in active_indexed}
        if not active_indexed or active_indexed != active_hashes.keys():
            return False
        for rel_path, expected_hash in active_hashes.items():
            if not _is_contained_context_path(self.repo_root, rel_path):
                return False
            path = self.repo_root / rel_path
            try:
                if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected_hash:
                    return False
            except OSError:
                return False
        return True

    @property
    def insights(self) -> dict[str, Any]:
        if self._insights is None:
            self._insights = self.load()
        return self._insights

    @property
    def available(self) -> bool:
        return bool(self.insights["available"])

    @property
    def stale(self) -> bool | None:
        return self.insights["stale"]

    @property
    def db_path(self) -> str | None:
        return self.insights["db_path"]

    def load(self) -> dict[str, Any]:
        empty = self._empty_insights()
        if not self.use_graph:
            self._insights = empty
            return empty

        safe_db, db_root = self._resolve_db_path()
        if safe_db is None:
            self._insights = empty
            return empty

        worktree_fallback = db_root != self.repo_root.resolve()
        imports: dict[str, set[str]] = {}
        imported_by: dict[str, set[str]] = {}
        calls: dict[str, set[str]] = {}
        called_by: dict[str, set[str]] = {}
        tested_by: dict[str, set[str]] = {}
        test_files: set[str] = set()
        indexed_files: set[str] = set()
        indexed_hashes: dict[str, str] = {}

        uri = f"file:{quote(str(safe_db), safe='/: '.strip())}?mode=ro"
        try:
            with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=2.0)) as conn:
                conn.execute("BEGIN")
                metadata: dict[str, str] = {}
                try:
                    for key, value in conn.execute("SELECT key, value FROM metadata"):
                        metadata[str(key)] = str(value)
                except sqlite3.Error:
                    pass

                db_repo_root = metadata.get("repo_root")
                graph_head_sha = (metadata.get("git_head_sha") or metadata.get("built_at_sha") or "").strip() or None
                repo_head = empty["repo_head_sha"]
                stale: bool | None = None
                if graph_head_sha and repo_head:
                    stale = not _shas_match(graph_head_sha, repo_head)

                node_cols = {row[1] for row in conn.execute("PRAGMA table_info(nodes)")}
                symbol_column = "symbol" if "symbol" in node_cols else "NULL"
                hash_column = "file_hash" if "file_hash" in node_cols else "NULL"
                qname_to_file: dict[str, str] = {}
                symbol_owners: dict[str, set[str]] = {}

                node_query = f"SELECT qualified_name, file_path, name, kind, is_test, {symbol_column}, {hash_column} FROM nodes"
                for qname, raw_fp, name, kind, is_test, symbol, file_hash in conn.execute(node_query):
                    rel_fp = _normalize_graph_path(raw_fp, self.repo_root, db_repo_root, db_root)
                    if not rel_fp:
                        continue
                    indexed_files.add(rel_fp)
                    if kind == "File" and file_hash:
                        indexed_hashes[rel_fp] = file_hash
                    if qname:
                        qname_to_file[str(qname)] = rel_fp
                    if is_test:
                        test_files.add(rel_fp)
                    elif kind not in ("File", "JsonPath"):
                        for sym in (name, symbol):
                            if sym:
                                symbol_owners.setdefault(str(sym), set()).add(rel_fp)

                edge_cols = {row[1] for row in conn.execute("PRAGMA table_info(edges)")}
                has_resolution = "target_resolution" in edge_cols
                edge_query = (
                    "SELECT kind, source_qualified, target_qualified, file_path, target_resolution "
                    "FROM edges WHERE kind IN ('IMPORTS_FROM', 'CALLS', 'INHERITS', 'TESTED_BY')"
                    if has_resolution
                    else "SELECT kind, source_qualified, target_qualified, file_path, NULL "
                    "FROM edges WHERE kind IN ('IMPORTS_FROM', 'CALLS', 'INHERITS', 'TESTED_BY')"
                )
                edge_rows = list(conn.execute(edge_query))
                conn.commit()

                for kind, src_q, tgt_q, raw_fp, target_res in edge_rows:
                    if kind == "IMPORTS_FROM":
                        src_file = _normalize_graph_path(raw_fp, self.repo_root, db_repo_root, db_root) or _normalize_graph_path(
                            src_q, self.repo_root, db_repo_root, db_root
                        )
                        tgt_file = _normalize_graph_path(tgt_q, self.repo_root, db_repo_root, db_root)
                        if src_file and tgt_file and src_file != tgt_file and tgt_file in indexed_files:
                            imports.setdefault(src_file, set()).add(tgt_file)
                            imported_by.setdefault(tgt_file, set()).add(src_file)
                            if src_file in test_files and tgt_file not in test_files:
                                tested_by.setdefault(tgt_file, set()).add(src_file)
                    elif kind in ("CALLS", "INHERITS"):
                        if target_res == "unresolved":
                            continue
                        tgt_file = qname_to_file.get(str(tgt_q)) if tgt_q else None
                        if not tgt_file:
                            continue
                        src_file = _normalize_graph_path(raw_fp, self.repo_root, db_repo_root, db_root) or (
                            qname_to_file.get(str(src_q)) if src_q else None
                        )
                        if src_file and src_file != tgt_file:
                            calls.setdefault(src_file, set()).add(tgt_file)
                            called_by.setdefault(tgt_file, set()).add(src_file)

                for kind, src_q, tgt_q, raw_fp, _target_res in edge_rows:
                    if kind != "TESTED_BY":
                        continue
                    test_file = _normalize_graph_path(raw_fp, self.repo_root, db_repo_root, db_root) or (
                        qname_to_file.get(str(tgt_q)) if tgt_q else None
                    )
                    if not test_file:
                        continue
                    src_key = str(src_q) if src_q else ""
                    if not src_key:
                        continue
                    if src_key in qname_to_file:
                        subj_file = qname_to_file[src_key]
                        if subj_file != test_file and subj_file not in test_files:
                            tested_by.setdefault(subj_file, set()).add(test_file)
                        continue
                    owners = symbol_owners.get(src_key, set())
                    test_links = imports.get(test_file, set()) | calls.get(test_file, set())
                    test_stem = Path(test_file).stem.lower()
                    for prefix in ("test_", "tests_"):
                        if test_stem.startswith(prefix):
                            test_stem = test_stem[len(prefix):]
                    for suffix in ("_tests", "_test", "tests", "test"):
                        if test_stem.endswith(suffix) and len(test_stem) > len(suffix):
                            test_stem = test_stem[:-len(suffix)]
                            break
                    if len(owners) == 1:
                        subj_file = next(iter(owners))
                        if subj_file == test_file or subj_file in test_files:
                            continue
                        if subj_file in test_links:
                            tested_by.setdefault(subj_file, set()).add(test_file)
                        elif not test_links and src_key not in COMMON_BARE_SYMBOLS:
                            tested_by.setdefault(subj_file, set()).add(test_file)
                    elif len(owners) > 1:
                        matched_any = False
                        if test_links:
                            for subj_file in owners:
                                if subj_file != test_file and subj_file not in test_files and subj_file in test_links:
                                    tested_by.setdefault(subj_file, set()).add(test_file)
                                    matched_any = True
                        if not matched_any and test_stem:
                            for subj_file in owners:
                                if subj_file != test_file and subj_file not in test_files:
                                    if Path(subj_file).stem.lower() == test_stem:
                                        tested_by.setdefault(subj_file, set()).add(test_file)

                if stale is not True:
                    if worktree_fallback:
                        stale_files = not self._matches_indexed_files(indexed_files, indexed_hashes)
                    else:
                        stale_files = self._is_source_mtime_stale(
                            safe_db,
                            indexed_files,
                            repo_head=repo_head if graph_head_sha else None,
                            indexed_hashes=indexed_hashes,
                        )
                    if stale_files:
                        stale = True

                result = {
                    "available": True,
                    "db_path": relative_display(safe_db, self.repo_root),
                    "stale": stale,
                    "graph_head_sha": graph_head_sha,
                    "repo_head_sha": repo_head,
                    "error": None,
                    "imports": imports,
                    "imported_by": imported_by,
                    "calls": calls,
                    "called_by": called_by,
                    "tested_by": tested_by,
                    "test_files": test_files,
                    "indexed_files": indexed_files,
                }
                self._insights = result
                return result
        except sqlite3.Error as exc:
            empty["error"] = str(exc)
            self._insights = empty
            return empty

    def context_for(
        self,
        write_scope: list[str],
        max_neighbors: int = DEFAULT_MAX_CONTEXT,
    ) -> tuple[list[str], int]:
        limit = _validate_max_context(max_neighbors)
        graph = self.insights
        neighbors: set[str] = set()
        if graph["available"]:
            for fp in _expand_scope_files(write_scope, graph):
                neighbors.update(graph["imports"].get(fp, set()))
                neighbors.update(graph["imported_by"].get(fp, set()))
                neighbors.update(graph["calls"].get(fp, set()))
                neighbors.update(graph["called_by"].get(fp, set()))
        candidate_ctx = [
            item
            for item in neighbors
            if not scopes_overlap([item], write_scope) and item not in graph["test_files"]
        ]
        return _bound_read_only_context(self.repo_root, candidate_ctx, max_context=limit)

    def covering_tests_for(self, write_scope: list[str]) -> list[str]:
        graph = self.insights
        covering: set[str] = set()
        if graph["available"]:
            for fp in _expand_scope_files(write_scope, graph):
                covering.update(graph["tested_by"].get(fp, set()))
        return sorted(covering)


def load_graph_insights(repo_root: Path, use_graph: bool = True) -> dict[str, Any]:
    return GraphAdapter(repo_root, use_graph=use_graph).load()
