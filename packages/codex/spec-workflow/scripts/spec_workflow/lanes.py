"""Deterministic wave/lane planning, handoff generation, and next-item selection."""

from __future__ import annotations

import ast
import json
import os
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import io_lock as _io_lock
from .deps import _DependencyPlanError, blocked_reasons, resolve_execution_dependencies
from .gates import evaluate_gate
from .io_lock import (
    DEFAULT_MAX_CONTEXT,
    dedupe_preserve_order,
    ensure_no_symlink_components,
    ensure_safe_path,
    load_json,
    markdown_bullets,
    markdown_reference_lines,
    now_iso,
    relative_display,
    render_template,
    slugify,
    unique_dated_file,
    write_text,
)
from .parser import (
    _expand_scope_files,
    _glob_fixed_prefix,
    _glob_to_regex,
    _is_directory_scope,
    _is_glob_pattern,
    _normalize_scope_path,
    detect_implementation_category,
    parse_spec_sections,
    scopes_overlap,
    summarize_text,
)
from .state import (
    implementation_slug,
    is_work_item,
    open_feature,
    relevant_validations_for_target,
    resolve_target,
    sync_state,
    work_items,
)
from .graph import (
    FALLBACK_PRUNE_DIRS,
    is_local_state_path,
    GraphAdapter,
    _is_contained_context_path,
    _validate_max_context,
)

_JS_TS_SOURCE_SUFFIXES = (".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs")
_JS_TS_TEST_SUFFIXES = (
    ".test.ts",
    ".spec.ts",
    ".test.tsx",
    ".spec.tsx",
    ".test.js",
    ".spec.js",
    ".test.jsx",
    ".spec.jsx",
    ".test.mts",
    ".spec.mts",
    ".test.cts",
    ".spec.cts",
    ".test.mjs",
    ".spec.mjs",
    ".test.cjs",
    ".spec.cjs",
)
_WORKSPACE_MARKERS = (
    "package.json",
    "pyproject.toml",
    "pytest.ini",
    "setup.cfg",
    "setup.py",
    "tox.ini",
    "go.mod",
    "Cargo.toml",
)
_PYTHON_PROJECT_MARKERS = ("pyproject.toml", "pytest.ini", "setup.cfg", "setup.py", "tox.ini")


def _is_js_ts_test_path(rel_path: str) -> bool:
    name = Path(rel_path).name.lower()
    return any(name.endswith(suffix) for suffix in _JS_TS_TEST_SUFFIXES)


def _is_py_test_path(rel_path: str) -> bool:
    name = Path(rel_path).name
    return name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))


def _is_go_test_path(rel_path: str) -> bool:
    return Path(rel_path).name.endswith("_test.go")


def _is_rust_integration_test_path(rel_path: str) -> bool:
    parts = [part for part in rel_path.replace("\\", "/").split("/") if part]
    if len(parts) < 2 or not parts[-1].endswith(".rs"):
        return False
    return parts[-2] == "tests" and parts[-1] not in ("mod.rs", "lib.rs", "main.rs")


def _is_test_file_path(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/").strip()
    if not norm or _is_glob_pattern(norm):
        return False
    if _is_js_ts_test_path(norm) or _is_py_test_path(norm) or _is_go_test_path(norm) or _is_rust_integration_test_path(norm):
        return True
    parts = [part for part in norm.split("/") if part]
    if parts and parts[0] == "tests" and norm.endswith(".py") and not Path(norm).name.startswith("_"):
        return True
    return False


def _argv_path(part: str) -> str:
    return "./" + part if part.startswith("-") else part


def _shell_join(parts: list[str]) -> str:
    return " ".join(shlex.quote(_argv_path(part)) for part in parts)


def _with_cwd(rel_dir: str, cmd: str) -> str:
    if not rel_dir or rel_dir == ".":
        return cmd
    return f"cd {shlex.quote('./' + rel_dir)} && {cmd}"


def _rel_dir_display(repo_root: Path, directory: Path) -> str:
    try:
        rel = directory.resolve().relative_to(repo_root.resolve()).as_posix()
        return rel or "."
    except ValueError:
        return "."


def _safe_is_file(repo_root: Path, candidate: Path) -> bool:
    if candidate.is_symlink() or not candidate.is_file():
        return False
    try:
        ensure_safe_path(repo_root, candidate, "workspace file")
    except SystemExit:
        return False
    return True


def _find_enclosing_root(repo_root: Path, rel_path: str, marker_names: tuple[str, ...]) -> Path | None:
    norm, _had_slash = _normalize_scope_path(rel_path)
    if not norm:
        return None
    root_resolved = repo_root.resolve()
    fixed = _glob_fixed_prefix(norm) if _is_glob_pattern(norm) else norm
    start = (root_resolved / fixed) if fixed and fixed != "." else root_resolved
    cur = start if start.is_dir() else start.parent
    while True:
        try:
            cur.relative_to(root_resolved)
        except ValueError:
            break
        if cur.is_dir() and not cur.is_symlink():
            for marker in marker_names:
                if _safe_is_file(repo_root, cur / marker):
                    return cur
        if cur == root_resolved:
            break
        cur = cur.parent
    return None


def _candidate_workspace_roots(repo_root: Path, rel_path: str) -> list[Path]:
    root_resolved = repo_root.resolve()
    start = (root_resolved / rel_path).parent
    roots: list[Path] = []
    seen: set[Path] = set()
    cur = start
    while True:
        try:
            cur.relative_to(root_resolved)
        except ValueError:
            break
        if cur.is_dir() and not cur.is_symlink():
            has_marker = any(_safe_is_file(repo_root, cur / m) for m in _WORKSPACE_MARKERS)
            has_test_dir = any(
                (cur / d).is_dir() and not (cur / d).is_symlink()
                for d in ("test", "tests", "__tests__")
            )
            if (has_marker or has_test_dir or cur == root_resolved) and cur not in seen:
                seen.add(cur)
                roots.append(cur)
        if cur == root_resolved:
            break
        cur = cur.parent
    if root_resolved not in seen:
        roots.append(root_resolved)
    return roots


def _expand_test_scope_on_disk(repo_root: Path, norm_pattern: str, is_dir_scope: bool) -> list[str]:
    root_resolved = repo_root.resolve()
    fixed = _glob_fixed_prefix(norm_pattern) if _is_glob_pattern(norm_pattern) else norm_pattern
    search_root = (root_resolved / fixed) if fixed and fixed != "." else root_resolved
    try:
        ensure_safe_path(repo_root, search_root, "test scope")
    except SystemExit:
        return []
    if not search_root.is_dir() or search_root.is_symlink():
        return []
    pattern_rx = _glob_to_regex(norm_pattern) if _is_glob_pattern(norm_pattern) else None
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(search_root, followlinks=False):
        kept_dirs: list[str] = []
        for dirname in sorted(dirnames):
            if dirname in FALLBACK_PRUNE_DIRS or dirname.startswith(".code-review-graph"):
                continue
            subdir = Path(dirpath) / dirname
            if subdir.is_symlink() or is_local_state_path(subdir.relative_to(root_resolved).as_posix()):
                continue
            kept_dirs.append(dirname)
        dirnames[:] = kept_dirs
        for filename in sorted(filenames):
            candidate = Path(dirpath) / filename
            if candidate.is_symlink():
                continue
            try:
                rel_fp = candidate.resolve().relative_to(root_resolved).as_posix()
            except (OSError, ValueError):
                continue
            if not _is_test_file_path(rel_fp):
                continue
            if pattern_rx is not None:
                if not pattern_rx.match(rel_fp):
                    continue
            elif is_dir_scope and norm_pattern != ".":
                if rel_fp != norm_pattern and not rel_fp.startswith(norm_pattern + "/"):
                    continue
            if _is_contained_context_path(repo_root, rel_fp):
                found.append(rel_fp)
    return found


def fallback_covering_tests(repo_root: Path, write_scope: list[str]) -> list[str]:
    root_resolved = repo_root.resolve()
    found: list[str] = []

    def _add_existing_file(candidate: Path) -> None:
        if not _safe_is_file(repo_root, candidate):
            return
        try:
            rel_fp = candidate.resolve().relative_to(root_resolved).as_posix()
        except (OSError, ValueError):
            return
        if _is_contained_context_path(repo_root, rel_fp):
            found.append(rel_fp)

    for raw_path in write_scope:
        norm, had_slash = _normalize_scope_path(raw_path)
        if not norm:
            continue
        is_glob = _is_glob_pattern(norm)
        is_dir = not is_glob and _is_directory_scope(norm, had_slash)
        if is_glob or is_dir:
            found.extend(_expand_test_scope_on_disk(repo_root, norm, is_dir))
            continue
        if not _is_contained_context_path(repo_root, norm):
            continue
        if _is_test_file_path(norm):
            found.append(norm)
            continue
        rel_path = Path(norm)
        stem = rel_path.stem
        if not stem:
            continue
        suffix = rel_path.suffix.lower()
        src_parent = root_resolved / rel_path.parent
        ws_roots = _candidate_workspace_roots(repo_root, norm)

        if suffix in _JS_TS_SOURCE_SUFFIXES:
            exts = dedupe_preserve_order([suffix, ".ts", ".tsx", ".js", ".jsx"])
            for kind in ("test", "spec"):
                for ext in exts:
                    _add_existing_file(src_parent / f"{stem}.{kind}{ext}")
                    _add_existing_file(src_parent / "__tests__" / f"{stem}.{kind}{ext}")
            for ws_root in ws_roots:
                try:
                    rel_in_ws = (root_resolved / norm).relative_to(ws_root)
                except ValueError:
                    continue
                sub_parts: tuple[str, ...] = ()
                if len(rel_in_ws.parts) >= 2 and rel_in_ws.parts[0] in ("src", "lib", "app"):
                    sub_parts = rel_in_ws.parts[1:-1]
                for test_dir_name in ("test", "tests", "__tests__"):
                    test_dir = ws_root / test_dir_name
                    if not test_dir.is_dir() or test_dir.is_symlink():
                        continue
                    search_dirs = [test_dir.joinpath(*sub_parts)] if sub_parts else []
                    search_dirs.append(test_dir)
                    for target_dir in search_dirs:
                        for kind in ("test", "spec"):
                            for ext in exts:
                                _add_existing_file(target_dir / f"{stem}.{kind}{ext}")
        elif suffix == ".py":
            _add_existing_file(src_parent / f"test_{stem}.py")
            _add_existing_file(src_parent / f"{stem}_test.py")
            for ws_root in ws_roots:
                try:
                    rel_in_ws = (root_resolved / norm).relative_to(ws_root)
                except ValueError:
                    continue
                sub_parts = ()
                if len(rel_in_ws.parts) >= 2 and rel_in_ws.parts[0] in ("src", "lib", "app", "scripts"):
                    sub_parts = rel_in_ws.parts[1:-1]
                for test_dir_name in ("tests", "test"):
                    test_dir = ws_root / test_dir_name
                    if not test_dir.is_dir() or test_dir.is_symlink():
                        continue
                    search_dirs = [test_dir.joinpath(*sub_parts)] if sub_parts else []
                    search_dirs.append(test_dir)
                    for target_dir in search_dirs:
                        _add_existing_file(target_dir / f"test_{stem}.py")
                        _add_existing_file(target_dir / f"{stem}_test.py")
        elif suffix == ".go":
            _add_existing_file(src_parent / f"{stem}_test.go")
        elif suffix == ".rs":
            if stem not in ("lib", "main", "mod"):
                cargo_root = _find_enclosing_root(repo_root, norm, ("Cargo.toml",))
                if cargo_root is not None:
                    for cand_name in (f"{stem}.rs", f"{stem}_test.rs", f"test_{stem}.rs"):
                        _add_existing_file(cargo_root / "tests" / cand_name)
        else:
            _add_existing_file(root_resolved / "tests" / f"test_{stem}.py")

    return sorted(set(found))


def _detect_js_test_runner(repo_root: Path, pkg_root: Path) -> str:
    pkg_file = pkg_root / "package.json"
    deps: set[str] = set()
    test_script = ""
    if _safe_is_file(repo_root, pkg_file):
        try:
            payload = json.loads(pkg_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = {}
        if isinstance(payload, dict):
            for dep_key in ("dependencies", "devDependencies", "peerDependencies"):
                block = payload.get(dep_key)
                if isinstance(block, dict):
                    deps.update(str(k).lower() for k in block)
            scripts = payload.get("scripts")
            if isinstance(scripts, dict):
                raw_test = scripts.get("test")
                if isinstance(raw_test, str):
                    test_script = raw_test.strip().lower()
    if (
        "vitest" in deps
        or "vitest" in test_script
        or any(_safe_is_file(repo_root, pkg_root / cfg) for cfg in ("vitest.config.ts", "vitest.config.js", "vitest.config.mts", "vitest.config.mjs"))
    ):
        return "vitest"
    if (
        "jest" in deps
        or "jest" in test_script
        or any(_safe_is_file(repo_root, pkg_root / cfg) for cfg in ("jest.config.ts", "jest.config.js", "jest.config.mjs", "jest.config.cjs"))
    ):
        return "jest"
    if test_script and "no test specified" not in test_script:
        return "npm-test"
    return ""


def _python_root_uses_pytest(repo_root: Path, py_root: Path, group_tests: list[str]) -> bool:
    if _safe_is_file(repo_root, py_root / "pytest.ini"):
        return True
    for conftest in (py_root / "conftest.py", py_root / "tests" / "conftest.py", py_root / "test" / "conftest.py"):
        if _safe_is_file(repo_root, conftest):
            return True
    root_resolved = repo_root.resolve()
    for test_rel in group_tests:
        if _safe_is_file(repo_root, (root_resolved / test_rel).parent / "conftest.py"):
            return True
    pyproject = py_root / "pyproject.toml"
    if _safe_is_file(repo_root, pyproject):
        try:
            text = pyproject.read_text(encoding="utf-8", errors="replace").lower()
        except OSError:
            text = ""
        if "[tool.pytest" in text or '"pytest' in text or "'pytest" in text:
            return True
    for cfg_name in ("setup.cfg", "tox.ini"):
        cfg_path = py_root / cfg_name
        if _safe_is_file(repo_root, cfg_path):
            try:
                text = cfg_path.read_text(encoding="utf-8", errors="replace").lower()
            except OSError:
                text = ""
            if "[tool:pytest]" in text or "[pytest]" in text:
                return True
    return False


def _python_runner_hint(path: Path) -> str | None:
    """Inspect test definitions without importing or running user code."""
    if not path.is_file() or path.is_symlink():
        return None
    try:
        module = ast.parse(path.read_bytes())
    except (OSError, SyntaxError, ValueError, RecursionError):
        return None
    unittest_hint = False
    for node in module.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
            return "pytest"
        if isinstance(node, ast.ClassDef):
            if any(getattr(base, "id", getattr(base, "attr", "")) in {"TestCase", "IsolatedAsyncioTestCase"}
                   for base in node.bases):
                unittest_hint = True
            elif node.name.startswith("Test"):
                return "pytest"
        if isinstance(node, ast.Import) and any(i.name == "unittest" for i in node.names):
            unittest_hint = True
        if isinstance(node, ast.ImportFrom) and node.module == "unittest":
            unittest_hint = True
    return "unittest" if unittest_hint else None


def _rel_path_within(root_rel: str, repo_rel_path: str) -> str:
    if not root_rel or root_rel == ".":
        return repo_rel_path
    prefix = root_rel.rstrip("/") + "/"
    if repo_rel_path.startswith(prefix):
        return repo_rel_path[len(prefix):]
    return repo_rel_path


def _canonical_contained_rel_path(repo_root: Path, raw_path: str) -> str | None:
    if not raw_path or "\x00" in raw_path:
        return None
    cleaned = raw_path.replace("\\", "/").strip()
    if not cleaned or cleaned.startswith("/") or _is_glob_pattern(cleaned):
        return None
    parts = [part for part in cleaned.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        return None
    candidate = repo_root.joinpath(*parts)
    try:
        resolved = ensure_safe_path(repo_root, candidate, "verification path")
        rel = resolved.relative_to(repo_root.resolve()).as_posix()
    except (SystemExit, OSError, ValueError):
        return None
    if not rel or rel == "." or rel == ".." or rel.startswith("../"):
        return None
    return rel


@dataclass
class VerificationPlan:
    tests: list[str]
    commands: list[str]
    preflight: list[str]
    unresolved: list[str]
    # Package-wide runners can read files outside their explicit test list.
    package_scopes: list[str]
    command_specs: list[tuple[str, list[str]]] = field(default_factory=list)


def _verification_plan(
    repo_root: Path, write_scope: list[str], covering_tests: list[str], *, allow_repo_check: bool = True,
) -> VerificationPlan:
    commands: list[str] = []
    command_specs: list[tuple[str, list[str]]] = []
    seen_commands: set[str] = set()
    packages: list[str] = []
    resolved: set[str] = set()
    root_resolved = repo_root.resolve()

    def _add_command(rel_root: str, flag_prefix: list[str], path_args: list[str] | tuple[str, ...] = ()) -> None:
        norm_cwd = rel_root or "."
        safe_paths = [_argv_path(p) for p in path_args]
        argv = [*flag_prefix, *safe_paths]
        cmd_parts = [shlex.quote(part) for part in flag_prefix]
        if safe_paths:
            cmd_parts.append(" ".join(shlex.quote(p) for p in safe_paths))
        display = _with_cwd(norm_cwd, " ".join(cmd_parts))
        if display not in seen_commands:
            seen_commands.add(display)
            commands.append(display)
            command_specs.append((norm_cwd, argv))

    py_files = dedupe_preserve_order(
        [
            rel
            for path in write_scope
            if (rel := _canonical_contained_rel_path(repo_root, path)) is not None and rel.endswith(".py")
        ]
    )
    preflight = ["python3 -m py_compile " + _shell_join(py_files)] if py_files else []

    safe_covering_tests = dedupe_preserve_order(
        [
            rel
            for test in covering_tests
            if (rel := _canonical_contained_rel_path(repo_root, test)) is not None
        ]
    )

    py_tests = [test for test in safe_covering_tests if test.endswith(".py")]
    if py_tests:
        py_groups: dict[str, tuple[Path, list[str]]] = {}
        for test in py_tests:
            py_root = _find_enclosing_root(repo_root, test, _PYTHON_PROJECT_MARKERS) or root_resolved
            rel_root = _rel_dir_display(repo_root, py_root)
            py_groups.setdefault(rel_root, (py_root, []))[1].append(test)
        for rel_root in sorted(py_groups):
            py_root, group_tests = py_groups[rel_root]
            if _python_root_uses_pytest(repo_root, py_root, group_tests):
                runner = "pytest"
            else:
                hints = {test: _python_runner_hint(root_resolved / test) for test in group_tests}
                group_tests = [test for test, hint in hints.items() if hint]
                if not group_tests:
                    continue
                runner = "pytest" if "pytest" in hints.values() else "unittest"
            rel_tests = [_rel_path_within(rel_root, t) for t in group_tests]
            _add_command(rel_root, ["python3", "-m", runner], rel_tests)
            resolved.update(group_tests)

    js_tests = [test for test in safe_covering_tests if _is_js_ts_test_path(test)]
    if js_tests:
        js_groups: dict[str, tuple[Path, list[str]]] = {}
        for test in js_tests:
            pkg_root = _find_enclosing_root(repo_root, test, ("package.json",))
            if pkg_root is None:
                continue
            rel_root = _rel_dir_display(repo_root, pkg_root)
            js_groups.setdefault(rel_root, (pkg_root, []))[1].append(test)
        for rel_root in sorted(js_groups):
            pkg_root, group_tests = js_groups[rel_root]
            runner = _detect_js_test_runner(repo_root, pkg_root)
            rel_tests = [_rel_path_within(rel_root, t) for t in group_tests]
            if runner == "vitest":
                _add_command(rel_root, ["npx", "vitest", "run"], rel_tests)
            elif runner == "jest":
                _add_command(rel_root, ["npx", "jest"], rel_tests)
            elif runner == "npm-test":
                _add_command(rel_root, ["npm", "test"])
                packages.append(rel_root)
            if runner:
                resolved.update(group_tests)
    else:
        js_pkg_roots: dict[str, Path] = {}
        for entry in write_scope:
            norm, _had_slash = _normalize_scope_path(entry)
            if not norm:
                continue
            is_js_entry = any(norm.lower().endswith(sfx) for sfx in _JS_TS_SOURCE_SUFFIXES + _JS_TS_TEST_SUFFIXES)
            if not is_js_entry:
                continue
            if _is_glob_pattern(norm):
                fixed = _glob_fixed_prefix(norm)
                if fixed and fixed != "." and not _is_contained_context_path(repo_root, fixed):
                    continue
            elif _canonical_contained_rel_path(repo_root, entry) is None:
                continue
            pkg_root = _find_enclosing_root(repo_root, norm, ("package.json",))
            if pkg_root is not None:
                js_pkg_roots.setdefault(_rel_dir_display(repo_root, pkg_root), pkg_root)
        for rel_root in sorted(js_pkg_roots):
            runner = _detect_js_test_runner(repo_root, js_pkg_roots[rel_root])
            if runner:
                packages.append(rel_root)
            if runner == "vitest":
                _add_command(rel_root, ["npx", "vitest", "run"])
            elif runner == "jest":
                _add_command(rel_root, ["npx", "jest"])
            elif runner == "npm-test":
                _add_command(rel_root, ["npm", "test"])

    go_tests = [test for test in safe_covering_tests if _is_go_test_path(test)]
    if go_tests:
        go_groups: dict[str, list[str]] = {}
        for test in go_tests:
            go_root = _find_enclosing_root(repo_root, test, ("go.mod",)) or root_resolved
            rel_root = _rel_dir_display(repo_root, go_root)
            rel_test = _rel_path_within(rel_root, test)
            pkg_dir = Path(rel_test).parent.as_posix()
            go_pkg = "." if pkg_dir in ("", ".") else f"./{pkg_dir}"
            go_groups.setdefault(rel_root, []).append(go_pkg)
            packages.append(Path(test).parent.as_posix())
            resolved.add(test)
        for rel_root in sorted(go_groups):
            pkgs = sorted(set(go_groups[rel_root]))
            _add_command(rel_root, ["go", "test"], pkgs)

    cargo_lib_roots: set[str] = set()
    cargo_bin_roots: set[str] = set()
    cargo_test_stems: dict[str, set[str]] = {}

    def _register_rust_path(rel_path: str, *, from_covering: bool) -> None:
        cargo_root = _find_enclosing_root(repo_root, rel_path, ("Cargo.toml",))
        if cargo_root is None:
            return
        rel_root = _rel_dir_display(repo_root, cargo_root)
        rel_in_pkg = _rel_path_within(rel_root, rel_path)
        parts = [part for part in rel_in_pkg.split("/") if part]
        if len(parts) == 2 and parts[0] == "tests" and parts[1].endswith(".rs") and parts[1] not in ("mod.rs", "lib.rs", "main.rs"):
            cargo_test_stems.setdefault(rel_root, set()).add(Path(parts[1]).stem)
            if from_covering:
                resolved.add(rel_path)
        elif parts and parts[0] == "src":
            if rel_in_pkg == "src/main.rs" or parts[1:2] == ["bin"]:
                cargo_bin_roots.add(rel_root)
            elif _safe_is_file(repo_root, cargo_root / "src" / "lib.rs"):
                cargo_lib_roots.add(rel_root)
                bin_dir = cargo_root / "src" / "bin"
                if rel_in_pkg == "src" and (
                    _safe_is_file(repo_root, cargo_root / "src" / "main.rs")
                    or (not bin_dir.is_symlink() and bin_dir.is_dir())
                ):
                    cargo_bin_roots.add(rel_root)
            elif _safe_is_file(repo_root, cargo_root / "src" / "main.rs"):
                cargo_bin_roots.add(rel_root)
            else:
                return
            if from_covering:
                resolved.add(rel_path)

    for test in safe_covering_tests:
        if test.endswith(".rs"):
            _register_rust_path(test, from_covering=True)

    for entry in write_scope:
        norm, had_slash = _normalize_scope_path(entry)
        if not norm:
            continue
        if _is_glob_pattern(norm) or _is_directory_scope(norm, had_slash):
            fixed = _glob_fixed_prefix(norm) if _is_glob_pattern(norm) else norm
            if not fixed or fixed == "." or not _is_contained_context_path(repo_root, fixed):
                continue
            if norm.endswith(".rs") or "/src" in ("/" + fixed):
                _register_rust_path(fixed, from_covering=False)
            continue
        rel = _canonical_contained_rel_path(repo_root, entry)
        if rel and rel.endswith(".rs"):
            _register_rust_path(rel, from_covering=False)

    for rel_root in sorted(cargo_lib_roots | cargo_bin_roots):
        targets = []
        if rel_root in cargo_lib_roots:
            targets.append("--lib")
        if rel_root in cargo_bin_roots:
            targets.append("--bins")
        _add_command(rel_root, ["cargo", "test", *targets])
        packages.append(rel_root)
    for rel_root in sorted(cargo_test_stems):
        for stem in sorted(cargo_test_stems[rel_root]):
            _add_command(rel_root, ["cargo", "test", "--test", stem])

    if allow_repo_check and not commands and not covering_tests and _safe_is_file(repo_root, repo_root / "scripts" / "check.py"):
        _add_command(".", ["python3", "scripts/check.py"])
        packages.append(".")
    return VerificationPlan(
        tests=safe_covering_tests,
        preflight=preflight,
        commands=commands,
        unresolved=[test for test in safe_covering_tests if test not in resolved],
        package_scopes=dedupe_preserve_order(packages),
        command_specs=command_specs,
    )


def derive_verification_commands(repo_root: Path, write_scope: list[str], covering_tests: list[str]) -> list[str]:
    plan = _verification_plan(repo_root, write_scope, covering_tests)
    return plan.preflight + plan.commands


def _plan_tests(
    repo_root: Path, adapter: GraphAdapter, scope: list[str], *, require_fresh_graph: bool = False,
) -> VerificationPlan:
    tests = set(fallback_covering_tests(repo_root, scope))
    skip_graph = require_fresh_graph and adapter.available and adapter.stale is not False
    if not skip_graph:
        tests.update(adapter.covering_tests_for(scope))
    return _verification_plan(repo_root, scope, sorted(tests), allow_repo_check=not skip_graph)


def resolve_lane_verification_command(repo_root: Path, target_id: str) -> tuple[str, list[str]]:
    with _io_lock.locked_specs(repo_root):
        _feature_dir, state = open_feature(repo_root, target_id)
        target_kind, record, _primary, _context = resolve_target(state, target_id)
        if target_kind != "spec" or not is_work_item(record):
            raise SystemExit(f"--from-lane requires a single numbered work-item target, got '{target_id}'.")
        scope = list(record.get("affected_files", []))
        adapter = GraphAdapter(repo_root, use_graph=True)
        plan = _plan_tests(repo_root, adapter, scope, require_fresh_graph=True)
    if plan.unresolved:
        raise SystemExit(
            f"Lane '{target_id}' has unresolved test files ({', '.join(plan.unresolved)}); "
            "supply an explicit command after --."
        )
    if not plan.command_specs:
        raise SystemExit(f"Lane '{target_id}' has no verification command; supply an explicit command after --.")
    if len(plan.command_specs) > 1:
        raise SystemExit(
            f"Lane '{target_id}' has multiple verification commands ({len(plan.command_specs)}); "
            "supply an explicit command after --."
        )
    cwd, argv = plan.command_specs[0]
    return cwd, list(argv)


def _spec_graph_relations(
    spec_a: dict[str, Any],
    spec_b: dict[str, Any],
    graph: dict[str, Any],
) -> tuple[bool, bool, bool]:
    if not graph.get("available"):
        return False, False, False
    scope_a = _expand_scope_files(spec_a.get("affected_files", []), graph)
    scope_b = _expand_scope_files(spec_b.get("affected_files", []), graph)
    imports = graph["imports"]
    calls = graph["calls"]
    tested_by = graph["tested_by"]
    a_to_b = False
    b_to_a = False
    test_coupled = False
    for fa in scope_a:
        deps_a = imports.get(fa, set()) | calls.get(fa, set())
        tests_a = tested_by.get(fa, set())
        for fb in scope_b:
            if fb in deps_a:
                a_to_b = True
            if fa in (imports.get(fb, set()) | calls.get(fb, set())):
                b_to_a = True
            if fb in tests_a or fa in tested_by.get(fb, set()):
                test_coupled = True
    return a_to_b, b_to_a, test_coupled


def _graph_info(adapter: GraphAdapter, strict: bool) -> dict[str, Any]:
    if strict and not adapter.use_graph:
        raise SystemExit("--strict-graph cannot be combined with --no-graph.")
    graph = adapter.insights
    if not adapter.use_graph:
        status = "disabled"
    elif not graph["available"]:
        status = "unavailable"
    elif graph["stale"]:
        status = "stale"
    elif graph["stale"] is None or not graph["indexed_files"]:
        status = "unverified"
    else:
        status = "fresh"
    if strict and status != "fresh":
        raise SystemExit(f"--strict-graph requires a fresh index. Graph is {status}. Refresh the index and retry.")
    return {
        "graph_status": status,
        "graph": {k: graph[k] for k in ("available", "db_path", "stale", "graph_head_sha", "repo_head_sha")},
    }


def plan_execution_waves(
    repo_root: Path,
    state: dict[str, Any],
    target_id: str,
    *,
    use_graph: bool = True,
    strict_graph: bool = False,
    cross_phase: bool = False,
    write_handoffs: bool = False,
    max_context: int = DEFAULT_MAX_CONTEXT,
) -> dict[str, Any]:
    max_context = _validate_max_context(max_context)
    target_kind, _record, primary_specs, _context = resolve_target(state, target_id)
    if target_kind == "spec":
        pending_specs = [spec for spec in primary_specs if spec["status"] != "done"]
    else:
        pending_specs = [spec for spec in primary_specs if is_work_item(spec) and spec["status"] != "done"]
        if not pending_specs and target_kind != "feature":
            pending_specs = [spec for spec in primary_specs if spec["status"] != "done"]

    graph_adapter = GraphAdapter(repo_root, use_graph=use_graph)
    graph_info = _graph_info(graph_adapter, strict_graph)
    graph = graph_adapter.insights
    feature_dir = ensure_safe_path(
        repo_root / ".specs", repo_root / ".specs" / state["feature_folder"], "feature directory"
    )
    phase_order = {phase["id"]: idx for idx, phase in enumerate(state.get("phases", []))}
    explicit_deps = resolve_execution_dependencies(state, pending_specs)
    blocker_specs = pending_specs
    blocker_deps = explicit_deps
    if target_kind != "feature":
        target_ids = explicit_deps.keys()
        blocker_specs = pending_specs + [
            spec for spec in work_items(state) if spec["status"] != "done" and spec["id"] not in target_ids
        ]
        blocker_deps = resolve_execution_dependencies(state, blocker_specs)
    all_blocked = blocked_reasons(state, blocker_specs, blocker_deps, phase_order, cross_phase)
    blocked = {spec["id"]: all_blocked[spec["id"]] for spec in pending_specs if spec["id"] in all_blocked}
    pending_specs = [spec for spec in pending_specs if spec["id"] not in blocked]
    tests = {s["id"]: _plan_tests(repo_root, graph_adapter, s.get("affected_files", [])) for s in pending_specs}
    # Workers own the recommended test files as well as the source paths.
    # Count package-wide checks as reads across their full package.
    scopes = {
        s["id"]: s.get("affected_files", []) + tests[s["id"]].tests + tests[s["id"]].package_scopes
        for s in pending_specs
    }
    coupled_map: dict[str, list[str]] = {spec["id"]: [] for spec in pending_specs}
    conflict_pairs: set[tuple[str, str]] = set()
    for i, spec_a in enumerate(pending_specs):
        scope_a = scopes[spec_a["id"]]
        for spec_b in pending_specs[i + 1:]:
            scope_b = scopes[spec_b["id"]]
            a_to_b, b_to_a, test_coupled = _spec_graph_relations(spec_a, spec_b, graph)
            any_graph = a_to_b or b_to_a or test_coupled
            if any_graph:
                coupled_map[spec_a["id"]].append(spec_b["id"])
                coupled_map[spec_b["id"]].append(spec_a["id"])
            conflict = False
            if scopes_overlap(scope_a, scope_b):
                conflict = True
            elif strict_graph and any_graph:
                conflict = True
            elif (a_to_b and b_to_a) or test_coupled:
                if spec_a.get("execution_mode", "auto") == "auto" or spec_b.get("execution_mode", "auto") == "auto":
                    conflict = True
            if conflict:
                conflict_pairs.add((spec_a["id"], spec_b["id"]))
                conflict_pairs.add((spec_b["id"], spec_a["id"]))

    norm_scopes: dict[str, list[str]] = {}
    invalid_scope_ids: set[str] = set()
    for spec in pending_specs:
        raw_scope = spec.get("affected_files", [])
        valid_scope = [p for p in raw_scope if _normalize_scope_path(p)[0]]
        norm_scopes[spec["id"]] = valid_scope
        if len(valid_scope) != len(raw_scope):
            invalid_scope_ids.add(spec["id"])

    def _is_parallel_eligible(spec: dict[str, Any]) -> bool:
        if spec.get("execution_mode", "auto") == "sequential":
            return False
        sid = spec["id"]
        return bool(norm_scopes.get(sid)) and sid not in invalid_scope_ids

    remaining: list[dict[str, Any]] = list(pending_specs)
    scheduled: set[str] = set()
    waves: list[dict[str, Any]] = []
    wave_num = 0

    while remaining:
        all_dep_ready = [
            spec
            for spec in remaining
            if all(dep in scheduled for dep in explicit_deps.get(spec["id"], set()))
        ]
        if cross_phase:
            ready = all_dep_ready
        elif all_dep_ready:
            min_ready_phase_idx = min(
                phase_order.get(spec.get("phase_id"), -1) for spec in all_dep_ready
            )
            ready = [
                spec
                for spec in all_dep_ready
                if phase_order.get(spec.get("phase_id"), -1) == min_ready_phase_idx
            ]
        else:
            ready = []
        if not ready:
            raise _DependencyPlanError("Dependency cycle or unsatisfiable phase barrier prevented wave scheduling.")

        # Resume active work only after dependency and phase checks.
        ready.sort(key=lambda spec: spec["status"] != "in-progress")
        wave_num += 1
        seed = ready[0]
        seed_solo = not _is_parallel_eligible(seed)
        if seed_solo:
            chosen_specs = [seed]
        else:
            chosen_specs = [seed]
            for cand in ready[1:]:
                if not _is_parallel_eligible(cand):
                    continue
                if any((cand["id"], existing["id"]) in conflict_pairs for existing in chosen_specs):
                    continue
                chosen_specs.append(cand)

        lanes: list[dict[str, Any]] = []
        for lane_idx, spec in enumerate(chosen_specs, start=1):
            write_scope = list(spec.get("affected_files", []))
            read_only_ctx, read_only_ctx_truncated = graph_adapter.context_for(
                write_scope, max_neighbors=max_context
            )
            verification = tests[spec["id"]]
            handoff_path = None
            if write_handoffs:
                handoff_result = _write_handoff(
                    repo_root, feature_dir, state, spec["id"], write_scope, read_only_ctx, verification
                )
                handoff_path = handoff_result["handoff_path"]
            scope_summary = ", ".join(write_scope) if write_scope else "no explicit file scope"
            verify_summary = "; ".join(verification.commands) or "supply a project test command"
            prompt_brief = (
                f"Implement `{spec['id']}` ({spec['title']}) from `{spec['path']}`. "
                f"Write scope: {scope_summary}. "
                f"Verify with: {verify_summary}."
            )
            lanes.append(
                {
                    "lane_id": f"wave-{wave_num}-lane-{lane_idx}",
                    "spec_id": spec["id"],
                    "phase_id": spec.get("phase_id"),
                    "status": spec["status"],
                    "title": spec["title"],
                    "path": spec["path"],
                    "execution_mode": spec.get("execution_mode", "auto"),
                    "depends_on": list(spec.get("depends_on", [])),
                    "write_scope": write_scope,
                    "recommended_test_scope": verification.tests,
                    "unresolved_tests": verification.unresolved,
                    "package_test_scope": verification.package_scopes,
                    "read_only_context": read_only_ctx,
                    "read_only_context_truncated": read_only_ctx_truncated,
                    "covering_tests": verification.tests,
                    "graph_coupled_with": list(coupled_map.get(spec["id"], [])),
                    "preflight_commands": verification.preflight,
                    "verification_commands": verification.commands,
                    "handoff_path": handoff_path,
                    "prompt_brief": prompt_brief,
                }
            )
            scheduled.add(spec["id"])

        waves.append(
            {
                "wave": wave_num,
                "parallel": len(lanes) > 1,
                "lanes": lanes,
            }
        )
        chosen_ids = {spec["id"] for spec in chosen_specs}
        remaining = [spec for spec in remaining if spec["id"] not in chosen_ids]

    edges: list[dict[str, str]] = []
    seen_edges: set[tuple[str, str, str]] = set()
    for spec in pending_specs:
        sid = spec["id"]
        for dep in sorted(explicit_deps.get(sid, set())):
            key = (dep, sid, "depends_on")
            if key not in seen_edges:
                seen_edges.add(key)
                edges.append({"from": dep, "to": sid, "reason": "depends_on"})
    for idx_w in range(len(waves) - 1):
        w_cur = waves[idx_w]["lanes"]
        w_nxt = waves[idx_w + 1]["lanes"]
        for la in w_cur:
            for lb in w_nxt:
                sa, sb = la["spec_id"], lb["spec_id"]
                if (sa, sb, "depends_on") in seen_edges:
                    continue
                if scopes_overlap(la["write_scope"], lb["write_scope"]):
                    reason = "write_overlap"
                elif scopes_overlap(scopes[sa], scopes[sb]):
                    reason = "test_overlap"
                elif sa in lb.get("graph_coupled_with", []) or sb in la.get("graph_coupled_with", []):
                    reason = "graph_coupled"
                else:
                    reason = "wave_barrier"
                key = (sa, sb, reason)
                if key not in seen_edges:
                    seen_edges.add(key)
                    edges.append({"from": sa, "to": sb, "reason": reason})

    ready = bool(waves) and evaluate_gate(repo_root, feature_dir, state, "pre-dispatch", cross_phase=cross_phase)["passed"]
    return {
        "feature_id": state["feature_id"],
        "target_id": target_id,
        "ready": ready,
        "blocked": [{"id": sid, "reason": reason} for sid, reason in blocked.items()],
        **graph_info,
        "waves": waves,
        "edges": edges,
    }


def _select_pending_feature(
    repo_root: Path,
    features: list[dict[str, Any]],
    *,
    use_graph: bool,
    strict_graph: bool,
    cross_phase: bool,
    max_context: int,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None, list[dict[str, str]]]:
    all_blocked: list[dict[str, str]] = []
    best: tuple[tuple[int, int], dict[str, Any], dict[str, Any], dict[str, Any]] | None = None
    first_dependency_error: _DependencyPlanError | None = None
    for idx, feature in enumerate(features):
        state = _synced_state(repo_root, feature)
        if not any(is_work_item(s) and s["status"] != "done" for s in state["specs"]):
            continue
        try:
            plan = plan_execution_waves(
                repo_root,
                state,
                feature["id"],
                use_graph=use_graph,
                strict_graph=strict_graph,
                cross_phase=cross_phase,
                write_handoffs=False,
                max_context=max_context,
            )
        except _DependencyPlanError as error:
            if first_dependency_error is None:
                first_dependency_error = error
            continue
        all_blocked.extend(plan["blocked"])
        if plan["waves"] and any(lane["status"] == "in-progress" for lane in plan["waves"][0]["lanes"]):
            rank = 0
        elif plan["ready"] and plan["waves"]:
            rank = 1
        elif plan["waves"]:
            rank = 2
        else:
            rank = 3
        key = (rank, idx)
        if best is None or key < best[0]:
            best = (key, feature, state, plan)
    if first_dependency_error is not None and (best is None or not best[3]["waves"]):
        raise first_dependency_error
    if best is None:
        return None, None, None, all_blocked
    return best[1], best[2], best[3], all_blocked


def command_lanes(
    repo_root: Path,
    target_id: str | None = None,
    *,
    use_graph: bool = True,
    strict_graph: bool = False,
    cross_phase: bool = False,
    write_handoffs: bool = False,
    max_context: int = DEFAULT_MAX_CONTEXT,
) -> dict[str, Any]:
    max_context = _validate_max_context(max_context)
    with _io_lock.locked_specs(repo_root):
        if not target_id:
            index = sync_state(repo_root)
            selected, state, selected_plan, _all_blocked = _select_pending_feature(
                repo_root,
                index.get("features", []),
                use_graph=use_graph,
                strict_graph=strict_graph,
                cross_phase=cross_phase,
                max_context=max_context,
            )
            if selected is None or state is None or selected_plan is None:
                return {
                    "feature_id": None,
                    "target_id": None,
                    "ready": False,
                    **_graph_info(GraphAdapter(repo_root, use_graph=use_graph), strict_graph),
                    "blocked": [],
                    "waves": [],
                    "edges": [],
                }
            if not write_handoffs:
                return selected_plan
            target_id = selected["id"]
        else:
            _feature_dir, state = open_feature(repo_root, target_id)
        return plan_execution_waves(
            repo_root,
            state,
            target_id,
            use_graph=use_graph,
            strict_graph=strict_graph,
            cross_phase=cross_phase,
            write_handoffs=write_handoffs,
            max_context=max_context,
        )


def _synced_state(repo_root: Path, feature: dict[str, Any]) -> dict[str, Any]:
    directory = ensure_safe_path(repo_root / ".specs", repo_root / feature["feature_path"], "feature directory")
    return load_json(ensure_safe_path(directory, directory / "state.json", "state file"), {})


def command_next(
    repo_root: Path,
    feature_id: str | None = None,
    *,
    use_graph: bool = True,
    strict_graph: bool = False,
    cross_phase: bool = False,
    max_context: int = DEFAULT_MAX_CONTEXT,
) -> dict[str, Any]:
    max_context = _validate_max_context(max_context)
    with _io_lock.locked_specs(repo_root):
        index = sync_state(repo_root)
        features = index["features"]
        if feature_id:
            features = [feature for feature in features if feature["id"] == feature_id]
            if not features:
                raise SystemExit(f"Unknown feature ID: {feature_id}")
        selected, _state, selected_plan, all_blocked = _select_pending_feature(
            repo_root,
            features,
            use_graph=use_graph,
            strict_graph=strict_graph,
            cross_phase=cross_phase,
            max_context=max_context,
        )
        if selected is None or selected_plan is None:
            graph_info = _graph_info(GraphAdapter(repo_root, use_graph=use_graph), strict_graph)
            return {"target": None, "ready": False, "blocked": [], "graph_status": graph_info["graph_status"]}
        if not selected_plan["waves"]:
            return {
                "target": None,
                "ready": False,
                "blocked": all_blocked,
                "graph_status": selected_plan["graph_status"],
            }
        wave = selected_plan["waves"][0]
        chosen = wave["lanes"][0]
        return {
            "target": chosen["spec_id"],
            "ready": selected_plan["ready"],
            "status": chosen["status"],
            "title": chosen["title"],
            "path": chosen["path"],
            "feature_id": selected["id"],
            "wave": wave["wave"],
            "parallel_available": wave["parallel"],
            "parallel_lanes": wave["lanes"],
            "blocked": selected_plan["blocked"],
            "graph_status": selected_plan["graph_status"],
        }


def handoff_destination(repo_root: Path, feature_dir: Path, out_path: str | None) -> tuple[Path, str]:
    if out_path:
        destination = Path(out_path).expanduser()
        if not destination.is_absolute():
            destination = (repo_root / destination).resolve()
        return destination, "selected directory"
    return feature_dir / "handoffs", "repo-local handoff"


def command_implement(
    repo_root: Path,
    target_id: str,
    *,
    out_path: str | None = None,
    category_override: str | None = None,
    use_graph: bool = True,
) -> dict[str, Any]:
    with _io_lock.locked_specs(repo_root):
        feature_dir, state = open_feature(repo_root, target_id)
        _, _, specs, _ = resolve_target(state, target_id)
        scope = dedupe_preserve_order([p for spec in specs for p in spec.get("affected_files", [])])
        adapter = GraphAdapter(repo_root, use_graph=use_graph)
        context, _ = adapter.context_for(scope, max_neighbors=DEFAULT_MAX_CONTEXT)
        return _write_handoff(
            repo_root, feature_dir, state, target_id, scope, context, _plan_tests(repo_root, adapter, scope),
            out_path=out_path, category_override=category_override,
        )


def _write_handoff(
    repo_root: Path, feature_dir: Path, state: dict[str, Any], target_id: str,
    write_scope: list[str], read_only_ctx: list[str], verification: VerificationPlan,
    *, out_path: str | None = None, category_override: str | None = None,
) -> dict[str, Any]:
    """Render the synchronized feature while its caller holds the specs lock."""
    target_kind, target_record, primary_specs, context_specs = resolve_target(state, target_id)
    primary_parsed = [
        parse_spec_sections(ensure_safe_path(feature_dir, repo_root / spec["path"], "spec file"))
        for spec in primary_specs
    ]

    target_text_parts = [state["feature_title"], target_record.get("title", "")]
    affected_areas: list[str] = []
    for parsed in primary_parsed:
        target_text_parts.append(parsed["title"])
        target_text_parts.extend(parsed["sections"].values())
        affected_areas.extend(parsed["affected_areas"])

    category, secondary_scores = detect_implementation_category(
        "\n".join(target_text_parts),
        write_scope,
        dedupe_preserve_order(affected_areas),
        explicit_override=category_override,
    )
    repo_slug = slugify(repo_root.name, max_length=32)
    semantic_slug = implementation_slug(repo_root, state, target_id, primary_specs, primary_parsed)
    handoff_label = f"{category}-{repo_slug}-{semantic_slug}"

    handoff_dir, route = handoff_destination(repo_root, feature_dir, out_path)
    if out_path is None:
        handoff_dir = ensure_safe_path(feature_dir, handoff_dir, "handoff directory")
    elif not Path(out_path).expanduser().is_absolute():
        handoff_dir = ensure_safe_path(repo_root, repo_root / Path(out_path).expanduser(), "handoff directory")
    else:
        handoff_dir = ensure_no_symlink_components(handoff_dir, "handoff directory")
    handoff_dir.mkdir(parents=True, exist_ok=True)
    handoff_path = ensure_safe_path(handoff_dir, unique_dated_file(handoff_dir, handoff_label, ".md"), "handoff file")

    summary_source = ""
    if primary_parsed:
        primary_sections = primary_parsed[0]["sections"]
        summary_source = primary_sections.get("objective") or primary_sections.get("why") or primary_parsed[0]["title"]
    summary_text = summarize_text(summary_source, target_record.get("title", state["feature_title"]))

    primary_refs = [
        (spec["title"], spec["path"], spec["id"])
        for spec in primary_specs
    ]
    context_refs = [
        (spec["title"], spec["path"], spec["id"])
        for spec in context_specs
    ]
    tracker_refs = [
        ("tracker", relative_display(feature_dir / "tracker.md", repo_root), "tracker"),
        ("state", relative_display(feature_dir / "state.json", repo_root), "state"),
    ]
    validation_refs = [
        (validation["target_kind"], validation["path"], validation["path"])
        for validation in relevant_validations_for_target(state, target_id, primary_specs)[-5:]
    ]

    exec_mode = target_record.get("execution_mode", "auto") if target_kind == "spec" else "auto"
    deps_list = list(target_record.get("depends_on", [])) if target_kind == "spec" else []
    secondary_text = ", ".join(f"{label}:{score}" for label, score in secondary_scores[:4])
    content = render_template(
        "implement-handoff.md.tmpl",
        {
            "classification": category,
            "label": handoff_label,
            "repo_name": repo_root.name,
            "feature_title": state["feature_title"],
            "feature_id": state["feature_id"],
            "target_title": target_record.get("title", state["feature_title"]),
            "target_id": target_id,
            "target_kind": target_kind,
            "target_status": target_record.get("status", state["status"]),
            "generated_at": now_iso(),
            "analysis_source": state.get("analysis_source") or "not recorded",
            "summary": summary_text,
            "route": route,
            "handoff_dir": relative_display(handoff_dir, repo_root),
            "secondary_signals": secondary_text or "No secondary signals recorded.",
            "primary_refs": markdown_reference_lines(primary_refs),
            "context_refs": markdown_reference_lines(context_refs),
            "tracker_refs": markdown_reference_lines(tracker_refs),
            "validation_refs": markdown_reference_lines(validation_refs),
            "execution_mode": exec_mode,
            "depends_on": markdown_bullets([f"`{d}`" for d in deps_list], empty_message="- none"),
            "write_scope": markdown_bullets([f"`{p}`" for p in write_scope]),
            "read_only_context": markdown_bullets([f"`{c}`" for c in read_only_ctx], empty_message="- none"),
            "covering_tests": markdown_bullets([f"`{t}`" for t in verification.tests]),
            "preflight_commands": markdown_bullets([f"`{c}`" for c in verification.preflight], empty_message="- none"),
            "verification_commands": markdown_bullets([f"`{c}`" for c in verification.commands]),
            "unresolved_tests": markdown_bullets([f"`{t}`" for t in verification.unresolved], empty_message="- none"),
        },
    )
    write_text(handoff_path, content)
    return {
        "handoff_path": relative_display(handoff_path, repo_root),
        "label": handoff_label,
        "category": category,
        "target_id": target_id,
        "route": route,
    }
