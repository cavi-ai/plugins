"""Local verification runs and the evidence shared by gates and resumption."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable

from .git_hygiene import git_head_sha, working_tree_violations
from .graph import compute_spec_hash
from .io_lock import ensure_safe_path, locked_specs, now_iso, relative_display, write_json
from .state import open_feature, save_feature, work_items


def fingerprints(root: Path, folder: Path, state: dict) -> dict[str, str]:
    """Bind an item to its context and transitive prerequisites, not unrelated siblings."""
    items = work_items(state)
    versions = state.get("reopened", {})
    hashes = {
        s["id"]: (compute_spec_hash(root, folder, [s]), versions.get(s["id"], 0))
        for s in state["specs"]
    }
    children = {p["id"]: p["spec_ids"] for p in state["phases"]}
    by_id = {s["id"]: s for s in state["specs"]}
    overviews = {s["phase_id"]: s["id"] for s in state["specs"] if Path(s["path"]).name.startswith("00-")}
    result = {}
    for spec in items:
        stack = [spec["id"]]
        seen = set()
        while stack:
            sid = stack.pop()
            if sid in seen:
                continue
            seen.add(sid)
            if sid in children:
                stack.extend(children[sid])
            elif sid in by_id:
                record = by_id[sid]
                stack.extend(record["depends_on"])
                for phase in (None, record["phase_id"]):
                    if phase in overviews:
                        stack.append(overviews[phase])
        values = [(sid, hashes.get(sid)) for sid in sorted(seen)]
        result[spec["id"]] = hashlib.sha256(json.dumps(values).encode()).hexdigest()
    return result


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _intact(root: Path, folder: Path, run: dict) -> bool:
    try:
        log = ensure_safe_path(folder, root / run["evidence"], "verification evidence")
        for name in ("stdout", "stderr"):
            path = ensure_safe_path(log, log / name, "verification output")
            if not path.is_file() or _digest(path) != run["digests"][name]:
                return False
        meta = ensure_safe_path(log, log / "result.json", "verification result")
        return meta.is_file() and json.loads(meta.read_text(encoding="utf-8")) == run
    except (KeyError, TypeError, OSError, ValueError, SystemExit):
        return False


def verification_status(root: Path, folder: Path, state: dict, head: str | None) -> dict:
    current = fingerprints(root, folder, state)
    latest = {}
    for run in state.get("runs", []):
        for sid in run["targets"]:
            latest[sid] = run
    stale, verified, intact = [], [], {}
    for sid, digest in current.items():
        run = latest.get(sid)
        if not run:
            reason = "no executed check"
        elif not head or run["head_sha"] != head:
            reason = "Git revision changed or unavailable"
        elif run["targets"][sid] != digest:
            reason = "item reopened or spec, context or prerequisite changed"
        elif run["exit_code"] != 0 or not run["passed"]:
            reason = run["reason"]
        else:
            key = id(run)  # Only share validation within this exact multi-target receipt.
            if key not in intact:
                intact[key] = _intact(root, folder, run)
            if intact[key]:
                verified.append(sid)
                continue
            reason = "missing or altered evidence"
        stale.append({"id": sid, "reason": reason, "last_command": run["argv"] if run else None})
    return {"feature_id": state["feature_id"], "head_sha": head, "verified": verified, "stale": stale}


def command_resume(root: Path, feature_id: str) -> dict:
    with locked_specs(root):
        folder, state = open_feature(root, feature_id)
        if feature_id != state["feature_id"]:
            raise SystemExit("Expected a feature ID.")
        return verification_status(root, folder, state, git_head_sha(root))


_ANSI_CSI = re.compile(rb"\x1b\[[0-?]*[ -/]*[@-~]")
_EMPTY_SUITE = re.compile(
    rb"(?i)^\s*(?:Ran 0 tests?\b|=*\s*no tests (?:ran|collected|found)\b|collected 0 items\b|"
    rb"no test files found\b|tests:\s+0 total\b|# tests 0\b|running 0 tests\b)"
)
_GO_EMPTY_SUITE = re.compile(
    rb"^\s*(?:\?\s+\S+\s+\[no test files\]|\S+\s+coverage:\s+0\.0% of statements)\s*$"
)
_GO_NO_TESTS_WARNING = re.compile(rb"(?i)^\s*testing:\s+warning:\s+no tests to run\b")
_GO_NO_TESTS_SUMMARY = re.compile(rb"^\s*ok\s+\S+\s+[^\r\n]*\[no tests to run\]\s*$")


def _clean_head(root: Path) -> str | None:
    head = git_head_sha(root)
    if not head or working_tree_violations(root):
        return None
    return head


DEFAULT_VERIFY_TIMEOUT = 600
_TRIVIAL_VERIFY_COMMANDS = frozenset({"true", ":", "echo"})


def _is_noop_command(argv: list[str]) -> bool:
    if not argv:
        return True
    cmd = Path(argv[0]).name
    if cmd in _TRIVIAL_VERIFY_COMMANDS:
        return True
    if cmd.startswith("python") and len(argv) == 3 and argv[1] == "-c":
        body = argv[2].strip()
        if body in {"", "pass", "None", "0", "..."}:
            return True
    return False


def command_verify(
    root: Path,
    targets: list[str],
    argv: list[str],
    cwd: str = ".",
    *,
    timeout: int = DEFAULT_VERIFY_TIMEOUT,
    from_lane: bool = False,
    lane_resolver: Callable[[Path, str], tuple[str, list[str]]] | None = None,
) -> dict[str, Any]:
    if from_lane:
        if argv:
            raise SystemExit("--from-lane cannot be combined with an explicit command after --.")
        if len(targets) != 1:
            raise SystemExit("--from-lane requires exactly one --target.")
        if cwd != ".":
            raise SystemExit("--from-lane cannot be combined with --cwd.")
        if lane_resolver is None:
            raise SystemExit("--from-lane requires a lane verification resolver.")
    elif not argv or not targets:
        raise SystemExit("Supply at least one work item and a command after --.")
    if timeout <= 0:
        raise SystemExit("Verification timeout must be a positive number of seconds.")
    with locked_specs(root):
        folder, state = open_feature(root, targets[0])
        hashes = fingerprints(root, folder, state)
        if any(t not in hashes for t in targets):
            raise SystemExit("Each --target must name a numbered work item in the same feature.")
        before = {t: hashes[t] for t in targets}
        head = _clean_head(root)
        if not head:
            raise SystemExit("Verification needs a clean Git worktree with a committed HEAD.")
        if from_lane and lane_resolver is not None:
            cwd, argv = lane_resolver(root, targets[0])
            folder, state = open_feature(root, targets[0])
            current = fingerprints(root, folder, state)
            if any(current.get(t) != digest for t, digest in before.items()) or head != _clean_head(root):
                raise SystemExit("Inputs changed during lane verification command resolution.")
        if not argv:
            raise SystemExit("Supply at least one work item and a command after --.")
        directory = ensure_safe_path(root, root / cwd, "verification directory")
        logs = ensure_safe_path(folder, folder / "evidence", "verification directory")
        logs.mkdir(exist_ok=True)
        log = Path(tempfile.mkdtemp(dir=logs))
    # Never hold the specs lock over a user command or execute text from a spec.
    started = now_iso()
    timed_out = False
    run_env = os.environ.copy()
    run_env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    with (log / "stdout").open("xb") as out, (log / "stderr").open("xb") as err:
        try:
            code = subprocess.run(
                argv, cwd=directory, env=run_env, stdout=out, stderr=err, check=False, timeout=timeout
            ).returncode
        except subprocess.TimeoutExpired:
            err.write(f"command timed out after {timeout}s\n".encode())
            code = 124
            timed_out = True
        except OSError as exc:
            err.write(str(exc).encode())
            code = 127
    with locked_specs(root):
        folder, state = open_feature(root, targets[0])
        log = ensure_safe_path(folder, log, "verification directory")
        paths = {k: ensure_safe_path(log, log / k, "verification output") for k in ("stdout", "stderr")}
        after = fingerprints(root, folder, state)
        reason = ""
        if timed_out:
            reason = f"command timed out after {timeout}s"
        elif code:
            reason = f"command exited {code}"
        elif _is_noop_command(argv):
            reason = "no-op command does not verify behavior"
        elif any(after.get(t) != digest for t, digest in before.items()) or head != _clean_head(root):
            reason = "inputs changed during verification"
        elif _empty_suite(*paths.values()):
            reason = "runner reported zero tests"
        elif any(argv[i:i + 2] == ["-m", "py_compile"] for i in range(1, len(argv))):
            reason = "compilation alone does not verify behavior"
        run = {
            "argv": argv, "cwd": relative_display(directory, root), "head_sha": head,
            "started": started, "finished": now_iso(), "exit_code": code, "targets": before,
            "passed": not reason, "reason": reason, "evidence": relative_display(log, root),
            "digests": {k: _digest(p) for k, p in paths.items()},
        }
        write_json(ensure_safe_path(log, log / "result.json", "verification result"), run)
        state.setdefault("runs", []).append(run)
        if reason:
            state["completion"] = {"status": "incomplete"}
            if state["status"] == "done":
                state["status"] = "in-progress"
        save_feature(root, folder, state)
        return run


_NONEMPTY_SUITE = re.compile(
    rb"(?i)^\s*(?:(?:ran|running) [1-9]\d* tests?\b|# tests [1-9]\d*\b|"
    rb"tests:\s+[1-9]\d* (?:passed|total)\b|=*\s*[1-9]\d* passed\b|"
    rb"Test Files\s+(?:[^\r\n]*\|\s*)?[1-9]\d*\s+passed\b)"
)
_GO_TEST_PASS = re.compile(rb"^\s*---\s+PASS:\s+\S+(?:\s+\([0-9.]+s\))?\s*$")
_GO_OK_SUMMARY = re.compile(
    rb"^\s*ok\s+\S+\s+(?:[0-9.]+s|\(cached\))(?!.*\[no tests to run\])(?:\s+coverage:[^\r\n]*)?\s*$"
)


def _empty_suite(*outputs: Path) -> bool:
    # Cargo and multi-package commands may also run empty doc-test suites.
    empty = False
    go_warnings = go_marked_empty = go_ok = 0
    for path in outputs:
        with path.open("rb") as stream:
            for line in stream:
                clean = _ANSI_CSI.sub(b"", line).rstrip(b"\r\n")
                if _NONEMPTY_SUITE.search(clean) or _GO_TEST_PASS.search(clean):
                    return False
                if _GO_NO_TESTS_WARNING.search(clean):
                    go_warnings += 1
                elif _GO_NO_TESTS_SUMMARY.search(clean):
                    go_marked_empty += 1
                elif _GO_OK_SUMMARY.search(clean):
                    go_ok += 1
                elif _EMPTY_SUITE.search(clean) or _GO_EMPTY_SUITE.search(clean):
                    empty = True
    # Go can stream a zero-test warning and emit an unmarked ok summary for that package.
    unmarked_empty = max(0, go_warnings - go_marked_empty)
    return (empty or go_warnings > 0 or go_marked_empty > 0) and go_ok <= unmarked_empty


def signing_payload(entry: dict) -> str:
    """Stable bytes for an external reviewer or CI signer, independent of local time."""
    fields = ("target_id", "reviewer", "verdict", "spec_hash", "head_sha", "epoch", "status", "ref")
    return json.dumps({k: entry[k] for k in fields if k in entry}, sort_keys=True, separators=(",", ":")) + "\n"


def signed_by(entry: dict, principal: str, signers: Path, root: Path) -> bool:
    if not entry.get("signature") or not re.fullmatch(r"[A-Za-z0-9_.@:+-]+", principal):
        return False
    if not signers.is_file() or signers.resolve().is_relative_to(root.resolve()):
        return False
    try:
        with tempfile.TemporaryDirectory() as tmp:
            signature = Path(tmp) / "result.sig"
            signature.write_text(entry["signature"], encoding="utf-8")
            verified = subprocess.run(
                ["ssh-keygen", "-Y", "verify", "-f", str(signers.resolve()), "-I", principal,
                 "-n", "spec-workflow", "-s", str(signature)],
                input=signing_payload(entry).encode(), capture_output=True, timeout=5, check=False,
            )
            return verified.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False
