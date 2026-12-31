"""Live CI provider checks (GitHub check-runs and commit statuses) bound to git HEAD."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

FAILING_CONCLUSIONS = frozenset({
    "failure",
    "timed_out",
    "cancelled",
    "action_required",
    "startup_failure",
    "stale",
})
PASSING_CONCLUSIONS = frozenset({"success", "skipped", "neutral"})

_GITHUB_REMOTE_RE = re.compile(
    r"^(?:https?://github\.com/|ssh://git@github\.com/|git@github\.com:)"
    r"([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?$"
)
_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def parse_github_repo_slug(remote_url: str) -> str | None:
    """Extract owner/repo from a GitHub HTTPS or SSH remote URL."""
    cleaned = (remote_url or "").strip()
    match = _GITHUB_REMOTE_RE.match(cleaned)
    return match.group(1) if match else None


def resolve_github_repo(repo_root: Path, *, runner: Any = subprocess.run) -> str:
    """Resolve the GitHub owner/repo slug from origin remote or gh repo view."""
    try:
        proc = runner(
            ["git", "remote", "get-url", "origin"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise SystemExit(f"Unable to inspect git remote origin: {exc}") from exc
    if proc.returncode == 0:
        slug = parse_github_repo_slug(proc.stdout)
        if slug:
            return slug

    try:
        gh_proc = runner(
            ["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=15,
        )
    except FileNotFoundError as exc:
        raise SystemExit("GitHub CLI ('gh') is required for live CI checks.") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise SystemExit(f"Unable to resolve GitHub repository via gh: {exc}") from exc

    slug = (gh_proc.stdout or "").strip()
    if gh_proc.returncode == 0 and _SLUG_RE.match(slug):
        return slug
    raise SystemExit("Unable to resolve a GitHub owner/repo slug for this checkout.")


def evaluate_github_checks(
    check_runs: list[dict[str, Any]],
    commit_statuses: list[dict[str, Any]],
    *,
    require_checks: bool = True,
) -> dict[str, Any]:
    """Deduplicate and classify GitHub check-runs and commit statuses (fail-closed)."""
    latest_runs: dict[tuple[str, int | None], dict[str, Any]] = {}
    for run in check_runs:
        if not isinstance(run, dict):
            continue
        name = str(run.get("name") or "").strip() or "unnamed-check"
        app = run.get("app")
        app_id = app.get("id") if isinstance(app, dict) else None
        key = (name, app_id if isinstance(app_id, int) else None)
        prev = latest_runs.get(key, {})
        prev_id = prev.get("id")
        cur_id = run.get("id")
        if isinstance(cur_id, int) and isinstance(prev_id, int) and cur_id < prev_id:
            continue
        latest_runs[key] = run

    latest_statuses: dict[str, dict[str, Any]] = {}
    for st in commit_statuses:
        if not isinstance(st, dict):
            continue
        ctx = str(st.get("context") or "").strip() or "unnamed-status"
        if ctx not in latest_statuses:
            latest_statuses[ctx] = st

    passed = 0
    skipped = 0
    failing: list[str] = []
    pending: list[str] = []
    first_fail_url: str | None = None
    first_pending_url: str | None = None
    first_pass_url: str | None = None

    for (name, _app_id), run in sorted(latest_runs.items(), key=lambda item: item[0][0]):
        status = str(run.get("status") or "").strip().lower()
        conclusion = str(run.get("conclusion") or "").strip().lower()
        url = str(run.get("html_url") or run.get("details_url") or "").strip() or None
        if status != "completed":
            pending.append(name)
            first_pending_url = first_pending_url or url
        elif conclusion in FAILING_CONCLUSIONS:
            failing.append(f"{name} ({conclusion})")
            first_fail_url = first_fail_url or url
        elif conclusion in PASSING_CONCLUSIONS:
            if conclusion == "skipped":
                skipped += 1
            else:
                passed += 1
                first_pass_url = first_pass_url or url
        else:
            label = conclusion or "unknown"
            failing.append(f"{name} ({label})")
            first_fail_url = first_fail_url or url

    for ctx in sorted(latest_statuses):
        st = latest_statuses[ctx]
        state = str(st.get("state") or "").strip().lower()
        url = str(st.get("target_url") or "").strip() or None
        if state == "success":
            passed += 1
            first_pass_url = first_pass_url or url
        elif state == "pending":
            pending.append(ctx)
            first_pending_url = first_pending_url or url
        else:
            label = state or "unknown"
            failing.append(f"{ctx} ({label})")
            first_fail_url = first_fail_url or url

    total = len(latest_runs) + len(latest_statuses)
    if failing:
        overall = "failed"
        reason = "Failing CI checks: " + ", ".join(failing)
        ref = first_fail_url or first_pending_url or first_pass_url
    elif pending:
        overall = "pending"
        reason = "Pending CI checks: " + ", ".join(pending)
        ref = first_pending_url or first_pass_url
    elif not passed and require_checks:
        overall = "pending"
        reason = "no CI checks passed for HEAD" if total else "no CI checks reported for HEAD yet"
        ref = None
    else:
        overall = "passed"
        reason = f"{passed} passed, {skipped} skipped" if skipped else f"{passed} passed"
        ref = first_pass_url

    return {
        "status": overall,
        "reason": reason,
        "total": total,
        "passed": passed,
        "skipped": skipped,
        "failed": len(failing),
        "pending_count": len(pending),
        "failing": failing,
        "pending": pending,
        "ref": ref,
    }


def _gh_api_records(endpoint: str, field: str, repo_root: Path, runner: Any) -> list[dict[str, Any]]:
    try:
        proc = runner(
            ["gh", "api", endpoint, "--paginate", "--slurp"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=20,
        )
    except FileNotFoundError as exc:
        raise SystemExit("GitHub CLI ('gh') is required for live CI checks.") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise SystemExit(f"GitHub API request failed for {endpoint}: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[:240]
        raise SystemExit(f"GitHub API request failed ({proc.returncode}) for {endpoint}: {detail}")
    try:
        pages = json.loads(proc.stdout)
    except ValueError as exc:
        raise SystemExit(f"Invalid JSON returned by gh api {endpoint}: {exc}") from exc
    if not isinstance(pages, list) or not pages:
        raise SystemExit(f"Unexpected payload shape from gh api {endpoint}.")
    records: list[dict[str, Any]] = []
    for page in pages:
        items = page.get(field) if isinstance(page, dict) else None
        if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
            raise SystemExit(f"Unexpected {field} page from gh api {endpoint}.")
        records.extend(items)
    return records


def fetch_github_ci(
    repo_root: Path,
    head_sha: str,
    *,
    pr: str | None = None,
    runner: Any = subprocess.run,
) -> dict[str, Any]:
    """Fetch and evaluate live GitHub check-runs and commit statuses for head_sha."""
    sha = (head_sha or "").strip()
    if not sha or not re.fullmatch(r"[0-9a-fA-F]{7,40}", sha):
        raise SystemExit(f"Invalid git HEAD SHA for live CI lookup: {head_sha!r}")
    slug = resolve_github_repo(repo_root, runner=runner)
    commit = f"repos/{slug}/commits/{sha}"
    check_runs = _gh_api_records(f"{commit}/check-runs?per_page=100", "check_runs", repo_root, runner)
    commit_statuses = _gh_api_records(f"{commit}/status?per_page=100", "statuses", repo_root, runner)
    result = evaluate_github_checks(check_runs, commit_statuses, require_checks=True)
    result.update(
        repo=slug,
        head_sha=sha,
        provider="github",
        basis="provider-gh",
    )
    if pr:
        result["pr"] = str(pr).strip()
    return result
