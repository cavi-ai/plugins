"""File locking, path containment, atomic I/O, templates, and shared constants."""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import tempfile
import threading
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterator

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None  # type: ignore[assignment]

try:
    import msvcrt
except ImportError:
    msvcrt = None  # type: ignore[assignment]

_SPEC_LOCK_GUARD = threading.Lock()

_SPEC_THREAD_LOCKS: dict[Path, threading.RLock] = {}

_HELD_SPEC_LOCKS: dict[tuple[int, Path], int] = {}

STATUS_VALUES = ("todo", "in-progress", "blocked", "done")

DEFAULT_MAX_CONTEXT = 8

IMPLEMENT_CATEGORY_VALUES = ("FRONTEND", "BACKEND", "DEVOPS", "K8S", "SCRIPTS", "CICD", "QA", "GENERAL")

DEFAULT_CONSTRAINTS = [
    "Do not introduce technical debt, insecure shortcuts, or redundant abstraction.",
    "Keep the implementation compatible with enterprise-grade security, privacy, and maintainability.",
    "Update the tracker and validation artifacts when scope or implementation status changes.",
]

VALIDATION_CATEGORIES = (
    "requirements_coverage",
    "architecture_maintainability",
    "security_privacy",
    "edge_cases_conflict_mitigation",
    "test_verification_readiness",
    "redundancy_technical_debt_risk",
)

SECTION_KEY_MAP = {
    "objective": "objective",
    "why": "why",
    "scope": "scope",
    "constraints": "constraints",
    "implementation approach": "implementation_approach",
    "affected areas": "affected_areas",
    "dependencies": "dependencies",
    "execution": "execution",
    "risks conflicts": "risks_conflicts",
    "validation checklist": "validation_checklist",
    "acceptance criteria": "acceptance_criteria",
}

REQUIRED_SECTIONS = (
    "objective",
    "why",
    "scope",
    "constraints",
    "implementation_approach",
    "affected_areas",
    "dependencies",
    "risks_conflicts",
    "validation_checklist",
    "acceptance_criteria",
)

LIGHT_REQUIRED_SECTIONS = (
    "objective",
    "scope",
    "constraints",
    "implementation_approach",
    "affected_areas",
    "risks_conflicts",
    "validation_checklist",
    "acceptance_criteria",
)

SCRIPT_DIR = Path(__file__).resolve().parent.parent

PLUGIN_ROOT = SCRIPT_DIR.parent

TEMPLATES_DIR = PLUGIN_ROOT / "assets" / "templates"

EXECUTION_MODES = ("auto", "parallel", "sequential")

KNOWN_DUNDER_NAMES = {
    "init", "main", "name", "file", "future", "pycache", "dunder", "all", "doc",
    "version", "spec", "path", "package", "class", "dict", "slots", "enter", "exit",
    "repr", "str", "eq", "ne", "lt", "le", "gt", "ge", "hash", "len", "iter", "next",
    "call", "getitem", "setitem", "delitem", "contains", "new", "del", "getattr",
    "setattr", "getattribute", "post_init", "annotations", "builtins", "loader",
}


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def today_string() -> str:
    return date.today().isoformat()


def slugify(text: str, max_length: int = 48) -> str:
    value = clean_inline_markdown(text).lower().replace("&", " and ")
    value = re.sub(r"['’]", "", value)
    value = re.sub(r"[^a-z0-9]+", "-", value)
    value = re.sub(r"-{2,}", "-", value).strip("-")
    if not value:
        value = "item"
    if len(value) <= max_length:
        return value
    cut = value[:max_length].rstrip("-")
    if "-" in cut:
        cut = cut[: cut.rfind("-")]
    return cut or value[:max_length]


def title_case_from_slug(slug: str) -> str:
    return " ".join(part.capitalize() for part in slug.split("-") if part)


def clean_inline_markdown(text: str) -> str:
    value = text.strip()
    code_spans: list[str] = []
    value = re.sub(
        r"`([^`]+)`",
        lambda m: (code_spans.append(m.group(1)), f"\x00CODE{len(code_spans) - 1}\x00")[1],
        value,
    )
    value = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", value)
    value = re.sub(r"\*\*([^*]+?)\*\*", r"\1", value)
    value = re.sub(r"\*([^*]+?)\*", r"\1", value)
    value = re.sub(
        r"(?<!\w)__([^_]+?)__(?!\w)",
        lambda m: m.group(0) if m.group(1) in KNOWN_DUNDER_NAMES else m.group(1),
        value,
    )
    value = re.sub(r"(?<!\w)_([^_]+?)_(?!\w)", r"\1", value)
    value = value.replace("`", "")
    for index, code_text in enumerate(code_spans):
        value = value.replace(f"\x00CODE{index}\x00", code_text)
    value = re.sub(r"\s+", " ", value)
    return value.strip(" -:")


def escape_table_cell(text: str) -> str:
    collapsed = re.sub(r"\s+", " ", str(text).replace("\r", " ").replace("\n", " ")).strip()
    return collapsed.replace("|", "\\|")


def ensure_safe_path(root: Path, path: Path, label: str = "path") -> Path:
    if root.is_symlink():
        raise SystemExit(f"{label} root is a symbolic link: {root}")
    base = root.resolve()
    try:
        rel_parts = path.relative_to(root).parts
    except ValueError:
        try:
            rel_parts = path.resolve().relative_to(base).parts
        except ValueError as exc:
            raise SystemExit(f"{label} escapes {root}: {path}") from exc
    current = base
    for part in rel_parts:
        current = current / part
        if current.is_symlink():
            raise SystemExit(f"{label} contains a symbolic link: {current}")
    resolved = current.resolve()
    if not resolved.is_relative_to(base):
        raise SystemExit(f"{label} escapes {base}: {resolved}")
    return resolved


def ensure_no_symlink_components(target: Path, label: str = "path") -> Path:
    raw = target.expanduser()
    if not raw.is_absolute():
        raw = Path(os.path.abspath(os.fspath(Path.cwd()))) / raw
    prefix = Path(raw.anchor)
    for part in raw.parts[1:]:
        if part in ("", "."):
            continue
        if part == "..":
            raise SystemExit(f"{label} must not contain '..' segment: {target}")
        prefix = prefix / part
        if prefix.is_symlink():
            if sys.platform == "darwin" and prefix.parent == Path("/") and prefix.name in ("var", "tmp", "etc"):
                link_target = Path("/private") / prefix.name
                if (
                    prefix.parent / prefix.readlink() == link_target
                    and not link_target.parent.is_symlink()
                    and not link_target.is_symlink()
                ):
                    prefix = link_target
                    continue
            raise SystemExit(f"{label} contains symlink component: {prefix}")
    return prefix.resolve()


def normalize_heading_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def ensure_parent(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)


@contextlib.contextmanager
def locked_specs(repo_root: Path) -> Iterator[None]:
    spec_root = ensure_safe_path(repo_root, repo_root / ".specs", ".specs")
    spec_root.mkdir(parents=True, exist_ok=True)
    lock_path = ensure_safe_path(spec_root, spec_root / ".lock", "specs lock file")
    with _SPEC_LOCK_GUARD:
        thread_lock = _SPEC_THREAD_LOCKS.get(lock_path)
        if thread_lock is None:
            thread_lock = threading.RLock()
            _SPEC_THREAD_LOCKS[lock_path] = thread_lock
    thread_key = (threading.get_ident(), lock_path)
    with thread_lock:
        with _SPEC_LOCK_GUARD:
            depth = _HELD_SPEC_LOCKS.get(thread_key, 0)
            if depth > 0:
                _HELD_SPEC_LOCKS[thread_key] = depth + 1
                reentrant = True
            else:
                reentrant = False
        if reentrant:
            try:
                yield
            finally:
                with _SPEC_LOCK_GUARD:
                    _HELD_SPEC_LOCKS[thread_key] -= 1
            return

        open_flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(str(lock_path), open_flags, 0o600)
        except OSError as exc:
            raise SystemExit(f"Unable to open specs lock file {lock_path}: {exc}") from exc
        locked = False
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX)
                locked = True
            elif msvcrt is not None:  # pragma: no cover - Windows fallback
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
                locked = True
            with _SPEC_LOCK_GUARD:
                _HELD_SPEC_LOCKS[thread_key] = 1
            yield
        finally:
            with _SPEC_LOCK_GUARD:
                remaining_depth = _HELD_SPEC_LOCKS.get(thread_key, 0) - 1
                if remaining_depth <= 0:
                    _HELD_SPEC_LOCKS.pop(thread_key, None)
                else:
                    _HELD_SPEC_LOCKS[thread_key] = remaining_depth
            if locked:
                with contextlib.suppress(OSError):
                    if fcntl is not None:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                    elif msvcrt is not None:  # pragma: no cover - Windows fallback
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            with contextlib.suppress(OSError):
                os.close(fd)


def write_text(path: Path, content: str) -> None:
    ensure_parent(path)
    payload = content.rstrip() + "\n"
    tmp_fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    fd_closed = False
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as handle:
            fd_closed = True
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        if not fd_closed:
            with contextlib.suppress(OSError):
                os.close(tmp_fd)
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, payload: Any) -> None:
    write_text(path, json.dumps(payload, indent=2, sort_keys=False))


def render_template(name: str, context: dict[str, Any]) -> str:
    template = (TEMPLATES_DIR / name).read_text(encoding="utf-8")

    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in context:
            raise KeyError(f"Missing template value '{key}' in {name}")
        return str(context[key])

    return re.sub(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", replace, template)


def markdown_bullets(items: list[str], empty_message: str = "- None recorded.") -> str:
    clean_items = [item.strip() for item in items if item and item.strip()]
    if not clean_items:
        return empty_message
    return "\n".join(f"- {item}" for item in clean_items)


def markdown_checklist(items: list[str], empty_message: str = "- [ ] None recorded.") -> str:
    clean_items = [item.strip() for item in items if item and item.strip()]
    if not clean_items:
        return empty_message
    return "\n".join(f"- [ ] {item}" for item in clean_items)


def dedupe_preserve_order(items: list[str]) -> list[str]:
    return list(dict.fromkeys(item for item in items if item))


def relative_display(path: Path, root: Path) -> str:
    try:
        return str(path.resolve().relative_to(root.resolve()))
    except ValueError:
        return str(path.resolve())


def unique_dated_file(directory: Path, stem: str, suffix: str) -> Path:
    candidate = directory / f"{stem}{suffix}"
    if not candidate.exists() and not candidate.is_symlink():
        return candidate
    for index in range(1, 100):
        next_candidate = directory / f"{stem}--{index:02d}{suffix}"
        if not next_candidate.exists() and not next_candidate.is_symlink():
            return next_candidate
    raise RuntimeError(f"Unable to allocate a unique file name for {stem}{suffix}.")


def markdown_reference_lines(entries: list[tuple[str, str, str]]) -> str:
    if not entries:
        return "- None recorded."
    lines = []
    for label, absolute_path, identifier in entries:
        lines.append(f"- {label}: `{identifier}`")
        lines.append(f"  Path: `{absolute_path}`")
    return "\n".join(lines)

COMPLETION_SECTIONS = (
    ("Why We Made This Feature", "why"),
    ("What Problems It Solved", "problems_solved"),
    ("What Files Were Affected", "files_affected"),
    ("Additional Notes", "additional_notes"),
    ("Completion Date", "completion_date"),
)
