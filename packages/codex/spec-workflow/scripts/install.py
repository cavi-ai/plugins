#!/usr/bin/env python3
"""Preview, install, upgrade, and uninstall spec-workflow for one host directory."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

SCOPES = ("user", "project")
OWNERSHIP = ".spec-workflow-install.json"
IDENTITY = "spec-workflow"
SHARED = (
    "plugin.json", "skills/spec-workflow/SKILL.md", "scripts/spec_cli.py", "scripts/spec_workflow", "assets", "references",
)


def plugin_root() -> Path:
    return Path(__file__).resolve().parent.parent


def adapters(root: Path) -> dict[str, Path]:
    return {path.parent.name: path for path in sorted(root.glob("providers/*/install.json"))}


HOSTS = tuple(adapters(plugin_root()))


def read_adapter(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def command_directory(root: Path, adapter: dict) -> str | None:
    if field := adapter.get("commands"):
        manifest = read_adapter(root / adapter["manifests"][0])
        directory = manifest.get(field)
        if not directory or not _assert_safe_child(root, directory, "command source").is_dir():
            raise SystemExit(f"Missing command directory in {adapter['manifests'][0]}: {directory}")
        return Path(directory).as_posix()
    return adapter.get("command_dir")


def _validate_relpath(relative: str) -> Path:
    if not isinstance(relative, str) or not relative or "\\" in relative:
        raise SystemExit(f"Invalid relative path: {relative!r}")
    rel = Path(relative)
    if rel.is_absolute() or rel.drive or rel.root:
        raise SystemExit(f"Path must be relative: {relative!r}")
    if any(part in ("", ".", "..") for part in rel.parts):
        raise SystemExit(f"Unsafe relative path: {relative!r}")
    if rel.as_posix() == OWNERSHIP:
        raise SystemExit(f"Managed file path collides with ownership marker: {relative!r}")
    return rel


def _assert_safe_segments(anchor: Path, target: Path, label: str) -> Path:
    if anchor.is_symlink():
        raise SystemExit(f"{label} root is a symbolic link: {anchor}")
    base = anchor.resolve()
    try:
        rel_parts = target.relative_to(anchor).parts
    except ValueError:
        try:
            rel_parts = target.relative_to(base).parts
        except ValueError as exc:
            raise SystemExit(f"{label} escapes root {anchor}: {target}") from exc
    current = base
    for part in rel_parts:
        current = current / part
        if current.is_symlink():
            raise SystemExit(f"{label} contains a symbolic link: {current}")
    resolved = current.resolve()
    if not resolved.is_relative_to(base):
        raise SystemExit(f"{label} escapes root {base}: {resolved}")
    return resolved


def _assert_safe_child(root: Path, relative: str, label: str) -> Path:
    rel = _validate_relpath(relative)
    base = root.resolve()
    current = base
    for part in rel.parts:
        current = current / part
        if current.is_symlink():
            raise SystemExit(f"{label} contains a symbolic link: {current}")
    resolved = current.resolve()
    if not resolved.is_relative_to(base):
        raise SystemExit(f"{label} escapes root {base}: {resolved}")
    return resolved


def iter_files(root: Path, relative: str) -> list[str]:
    path = _assert_safe_child(root, relative, "source")
    if not path.exists():
        raise SystemExit(f"Missing package file: {relative}")
    if path.is_file():
        return [Path(relative).as_posix()]
    if not path.is_dir():
        raise SystemExit(f"Source path is not a regular file or directory: {relative}")
    files: list[str] = []
    base = root.resolve()
    for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
        current_dir = Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
        for dirname in dirnames:
            candidate_dir = current_dir / dirname
            if candidate_dir.is_symlink():
                raise SystemExit(f"Source directory contains a symbolic link: {candidate_dir}")
        for filename in sorted(filenames):
            if filename.endswith(".pyc"):
                continue
            item = current_dir / filename
            if item.is_symlink():
                raise SystemExit(f"Source file is a symbolic link: {item}")
            if not item.is_file():
                raise SystemExit(f"Source entry is not a regular file: {item}")
            resolved_item = item.resolve()
            if not resolved_item.is_relative_to(base):
                raise SystemExit(f"Source file escapes root {base}: {item}")
            files.append(resolved_item.relative_to(base).as_posix())
    return sorted(files)


def package_files(source: Path, host: str) -> list[tuple[str, str]]:
    adapter = read_adapter(adapters(source)[host])
    skill_root = adapter.get("skill_root")
    files: list[tuple[str, str]] = []
    for relative in SHARED:
        for path in iter_files(source, relative):
            dest = path if skill_root is None else (
                Path(skill_root) / path.removeprefix("skills/spec-workflow/")
            ).as_posix()
            files.append((path, dest))
    mappings = adapter.get("files", {})
    if adapter.get("commands") and (directory := command_directory(source, adapter)):
        mappings[directory] = directory
    for relative, dest in mappings.items():
        for path in iter_files(source, relative):
            suffix = Path(path).relative_to(relative)
            files.append((path, (Path(dest) / suffix).as_posix()))
    return sorted(files)


def destination_with_scope_root(
    host: str,
    scope: str,
    *,
    home: Path,
    project: Path,
    state_dir: Path | None,
    config_home: Path | None,
) -> tuple[Path, Path]:
    adapter = read_adapter(adapters(plugin_root())[host])
    if scope == "project":
        return project / _validate_relpath(adapter["project"]), project
    override = {"state_dir": state_dir, "config_home": config_home}.get(adapter.get("user_override"))
    base = override or home / adapter.get("user_base", "")
    return base / _validate_relpath(adapter["user"]), override or home


def destination_root(
    host: str,
    scope: str,
    *,
    home: Path,
    project: Path,
    state_dir: Path | None,
    config_home: Path | None,
) -> Path:
    target, _ = destination_with_scope_root(
        host, scope, home=home, project=project, state_dir=state_dir, config_home=config_home
    )
    return target


def build_plan(
    source: Path,
    host: str,
    scope: str,
    *,
    home: Path,
    project: Path,
    state_dir: Path | None,
    config_home: Path | None,
) -> dict:
    if host not in HOSTS or host not in adapters(source):
        raise SystemExit(f"Unsupported host: {host}")
    if scope not in SCOPES:
        raise SystemExit("scope must be user or project")
    target, scope_root = destination_with_scope_root(
        host, scope, home=home, project=project, state_dir=state_dir, config_home=config_home
    )
    files = []
    for source_rel, dest_rel in package_files(source, host):
        _validate_relpath(dest_rel)
        source_path = _assert_safe_child(source, source_rel, "source")
        digest = hashlib.sha256(source_path.read_bytes()).hexdigest()
        files.append({"source": source_rel, "path": dest_rel, "sha256": digest})
    plan = {
        "host": host,
        "scope": scope,
        "destination": str(target),
        "scope_root": str(scope_root),
        "files": files,
    }
    plan["preview_hash"] = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()
    return plan


def _read_ownership_record(target: Path) -> set[str]:
    marker = target / OWNERSHIP
    if marker.is_symlink():
        raise SystemExit(f"ownership marker is a symbolic link: {marker}")
    if not marker.exists():
        return set()
    if not marker.is_file():
        raise SystemExit(f"ownership marker must be a regular file: {marker}")
    record = json.loads(marker.read_text(encoding="utf-8"))
    if record.get("identity") != IDENTITY or not isinstance(record.get("files"), list):
        raise SystemExit(f"invalid ownership record: {marker}")
    owned: set[str] = set()
    for entry in record["files"]:
        rel = _validate_relpath(entry)
        owned.add(rel.as_posix())
    return owned


def _remove_owned_pycache(py_file: Path, stop_at: Path) -> None:
    if py_file.suffix != ".py":
        return
    stop_resolved = stop_at.resolve()
    pycache = py_file.parent / "__pycache__"
    if pycache.is_symlink() or not pycache.is_dir():
        return
    pycache_resolved = pycache.resolve()
    if not pycache_resolved.is_relative_to(stop_resolved):
        return
    prefix = f"{py_file.stem}."
    for entry in sorted(pycache.iterdir()):
        if entry.is_symlink() or not entry.is_file():
            continue
        if entry.name.startswith(prefix) and entry.name.endswith(".pyc"):
            try:
                entry.unlink()
            except OSError:
                pass
    try:
        pycache.rmdir()
    except OSError:
        pass


def _prune_empty_parents(path: Path, stop_at: Path) -> None:
    stop_resolved = stop_at.resolve()
    parent = path.parent
    while parent != stop_resolved and parent.is_relative_to(stop_resolved):
        if parent.is_symlink():
            break
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent


def _atomic_write_bytes(dest: Path, data: bytes) -> None:
    if dest.is_symlink():
        raise SystemExit(f"destination is a symbolic link: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=str(dest.parent),
            prefix=f".{dest.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = tmp_file.name
            tmp_file.write(data)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.replace(tmp_path, str(dest))
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


@contextmanager
def _acquire_target_lock(target: Path) -> Iterator[None]:
    lock_path = target.parent / f".{target.name}.{IDENTITY}.lock"
    if lock_path.is_symlink():
        raise SystemExit(f"lockfile is a symbolic link: {lock_path}")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_RDWR
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(str(lock_path), flags, 0o600)
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        # Keep the lock path stable for processes that already opened it.
        if fcntl is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)


def execute_plan(source: Path, plan: dict, confirm: str) -> None:
    if confirm != plan["preview_hash"]:
        raise SystemExit(f"write requires exact preview hash: {plan['preview_hash']}")
    target_raw = Path(plan["destination"])
    scope_root = Path(plan["scope_root"]) if "scope_root" in plan else target_raw.parent
    target = _assert_safe_segments(scope_root, target_raw, "destination")
    if target.exists() and not target.is_dir():
        raise SystemExit(f"destination exists and is not a directory: {target}")

    with _acquire_target_lock(target):
        existed_target_before = target.exists()
        owned = _read_ownership_record(target)
        current_paths: set[str] = set()

        for file in plan["files"]:
            rel = _validate_relpath(file["path"]).as_posix()
            current_paths.add(rel)
            destination = _assert_safe_child(target, rel, "destination")
            if destination.exists() and rel not in owned:
                raise SystemExit(f"refusing to overwrite unowned file: {destination}")
            if destination.exists() and not destination.is_file():
                raise SystemExit(f"destination exists and is not a regular file: {destination}")

        stale_paths = sorted(owned - current_paths)
        for rel in stale_paths:
            stale_dest = _assert_safe_child(target, rel, "stale file")
            if stale_dest.exists() and not stale_dest.is_file():
                raise SystemExit(f"refusing to remove non-regular stale path: {stale_dest}")

        marker = target / OWNERSHIP
        prior_marker_bytes: bytes | None = marker.read_bytes() if marker.exists() else None
        prior_owned_bytes: dict[str, bytes] = {}
        for rel in sorted(owned):
            owned_dest = _assert_safe_child(target, rel, "owned file")
            if owned_dest.exists():
                if not owned_dest.is_file():
                    raise SystemExit(f"owned path is not a regular file: {owned_dest}")
                prior_owned_bytes[rel] = owned_dest.read_bytes()

        written_paths: list[str] = []
        unlinked_stale_paths: list[str] = []
        marker_mutated = False
        try:
            for file in plan["files"]:
                rel = _validate_relpath(file["path"]).as_posix()
                source_path = _assert_safe_child(source, file["source"], "source")
                destination = _assert_safe_child(target, rel, "destination")
                data = source_path.read_bytes()
                if hashlib.sha256(data).hexdigest() != file["sha256"]:
                    raise SystemExit(f"source changed after preview: {file['source']}")
                _atomic_write_bytes(destination, data)
                written_paths.append(rel)

            for rel in stale_paths:
                stale_dest = _assert_safe_child(target, rel, "stale file")
                if stale_dest.exists():
                    stale_dest.unlink()
                    unlinked_stale_paths.append(rel)
                    _remove_owned_pycache(stale_dest, target)
                    _prune_empty_parents(stale_dest, target)

            if marker.is_symlink():
                raise SystemExit(f"ownership marker is a symbolic link: {marker}")
            record = {"identity": IDENTITY, "files": sorted(current_paths)}
            marker_bytes = (json.dumps(record, indent=2) + "\n").encode("utf-8")
            _atomic_write_bytes(marker, marker_bytes)
            marker_mutated = True
        except BaseException:
            if marker_mutated:
                if prior_marker_bytes is not None:
                    if not marker.is_symlink():
                        _atomic_write_bytes(marker, prior_marker_bytes)
                elif marker.exists() and not marker.is_symlink():
                    marker.unlink()
            for rel in reversed(written_paths):
                if rel not in prior_owned_bytes:
                    dest = target / rel
                    if not dest.is_symlink() and dest.exists() and dest.is_file():
                        dest.unlink()
                        _prune_empty_parents(dest, target)
            touched_owned = set(written_paths) | set(unlinked_stale_paths)
            for rel in sorted(touched_owned):
                if rel in prior_owned_bytes:
                    dest = target / rel
                    if not dest.is_symlink():
                        _atomic_write_bytes(dest, prior_owned_bytes[rel])
            if not existed_target_before and target.exists() and target.is_dir() and not target.is_symlink():
                try:
                    target.rmdir()
                except OSError:
                    pass
            raise


def build_uninstall_plan(
    host: str,
    scope: str,
    *,
    home: Path,
    project: Path,
    state_dir: Path | None,
    config_home: Path | None,
) -> dict:
    if host not in HOSTS:
        raise SystemExit(f"Unsupported host: {host}")
    if scope not in SCOPES:
        raise SystemExit("scope must be user or project")
    target_raw, scope_root = destination_with_scope_root(
        host, scope, home=home, project=project, state_dir=state_dir, config_home=config_home
    )
    target = _assert_safe_segments(scope_root, target_raw, "destination")
    marker = target / OWNERSHIP
    if marker.is_symlink():
        raise SystemExit(f"ownership marker is a symbolic link: {marker}")
    if not marker.exists():
        raise SystemExit(f"No spec-workflow installation found at: {target}")
    owned = sorted(_read_ownership_record(target))
    for rel in owned:
        _assert_safe_child(target, rel, "owned file")
    plan = {
        "action": "uninstall",
        "host": host,
        "scope": scope,
        "destination": str(target_raw),
        "scope_root": str(scope_root),
        "files": owned,
        "remove_marker": OWNERSHIP,
        "remove_target_if_empty": target_raw.name == IDENTITY,
    }
    plan["preview_hash"] = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()
    return plan


def execute_uninstall_plan(plan: dict, confirm: str) -> dict:
    if confirm != plan["preview_hash"]:
        raise SystemExit(f"uninstall requires exact preview hash: {plan['preview_hash']}")
    target_raw = Path(plan["destination"])
    scope_root = Path(plan["scope_root"]) if "scope_root" in plan else target_raw.parent
    target = _assert_safe_segments(scope_root, target_raw, "destination")
    marker = target / OWNERSHIP
    if marker.is_symlink():
        raise SystemExit(f"ownership marker is a symbolic link: {marker}")
    if not marker.exists():
        raise SystemExit(f"No spec-workflow installation found at: {target}")

    with _acquire_target_lock(target):
        if marker.is_symlink():
            raise SystemExit(f"ownership marker is a symbolic link: {marker}")
        if not marker.exists():
            raise SystemExit(f"No spec-workflow installation found at: {target}")
        _read_ownership_record(target)

        removed = 0
        for rel in plan["files"]:
            file_path = _assert_safe_child(target, rel, "owned file")
            if file_path.exists():
                if not file_path.is_file():
                    raise SystemExit(f"refusing to remove non-regular owned path: {file_path}")
                file_path.unlink()
                removed += 1
                _remove_owned_pycache(file_path, target)
                _prune_empty_parents(file_path, target)

        if marker.is_symlink():
            raise SystemExit(f"ownership marker is a symbolic link: {marker}")
        marker.unlink()

        removed_target = False
        if target.name == IDENTITY:
            try:
                target.rmdir()
                removed_target = True
            except OSError:
                removed_target = False

    return {
        "uninstalled": str(target_raw),
        "removed_files": removed,
        "removed_target": removed_target,
    }


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Install or uninstall spec-workflow for one host.")
    parser.add_argument("--host", required=True, choices=HOSTS)
    parser.add_argument("--scope", required=True, choices=SCOPES)
    parser.add_argument("--project", default=".")
    parser.add_argument("--home")
    parser.add_argument("--state-dir", help="Override the selected adapter's user state directory.")
    parser.add_argument("--config-home", help="Override the selected adapter's user config directory.")
    parser.add_argument("--uninstall", action="store_true", help="Preview or confirm uninstall of owned files.")
    parser.add_argument("--confirm", help="Execute the previewed plan. Must match the preview hash.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    home = Path(args.home).expanduser() if args.home else Path.home()
    project = Path(args.project).expanduser().resolve()
    adapter = read_adapter(adapters(plugin_root())[args.host])
    if not args.home and args.scope == "user" and (env_name := adapter.get("user_env")):
        field = adapter["user_override"]
        if not getattr(args, field):
            setattr(args, field, os.environ.get(env_name))
    state_dir = Path(args.state_dir).expanduser() if args.state_dir else None
    config_home = Path(args.config_home).expanduser() if args.config_home else None

    if args.uninstall:
        plan = build_uninstall_plan(
            args.host, args.scope, home=home, project=project, state_dir=state_dir, config_home=config_home
        )
        if args.confirm:
            result = execute_uninstall_plan(plan, args.confirm)
            print(json.dumps(result, indent=2))
            return 0
        print(json.dumps(plan, indent=2))
        return 0

    source = plugin_root()
    plan = build_plan(
        source, args.host, args.scope, home=home, project=project, state_dir=state_dir, config_home=config_home
    )
    if args.confirm:
        execute_plan(source, plan, args.confirm)
        print(json.dumps({"installed": plan["destination"], "files": len(plan["files"])}, indent=2))
        return 0
    print(json.dumps(plan, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
