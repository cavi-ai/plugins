#!/usr/bin/env python3
"""Inspect repository CI/CD files and report waste as JSON.

Usage: inspect_ci.py [repo-path]
Reads workflow and pipeline files only. Does not query live CI, run jobs, or
install dependencies. Standard library only.
"""
import json
import os
import re
import sys
from dataclasses import dataclass
from textwrap import dedent

CI_FILES = (
    (".gitlab-ci.yml", "gitlab"),
    (".gitlab-ci.yaml", "gitlab"),
    ("Jenkinsfile", "jenkins"),
    ("azure-pipelines.yml", "azure"),
    ("azure-pipelines.yaml", "azure"),
    ("bitbucket-pipelines.yml", "bitbucket"),
    (".circleci/config.yml", "circleci"),
    (".circleci/config.yaml", "circleci"),
    (".buildkite/pipeline.yml", "buildkite"),
    (".buildkite/pipeline.yaml", "buildkite"),
    ("cloudbuild.yaml", "cloudbuild"),
    ("cloudbuild.yml", "cloudbuild"),
)
WORKFLOW_DIR = os.path.join(".github", "workflows")
CACHE_MARKERS = (
    "actions/cache",
    "actions/setup-node",
    "cache: npm",
    "cache: yarn",
    "cache: pnpm",
    "cache: pip",
    "cache: pipenv",
    "cache: poetry",
    "cache: gradle",
    "cache: maven",
    "cache: cargo",
    "cache: go",
    "cache: true",
    "pip cache",
    "npm cache",
)
INSTALL = re.compile(
    r"(?<![\w.-])(?:(npm)\s+(?:ci|install)|(yarn|pnpm|pip|poetry|bundle)\s+install"
    r"|(cargo)\s+fetch|(go)\s+mod\s+download)(?![\w-])"
)
VERSION_KEYS = ("python-version", "node-version", "go-version", "java-version", "ruby-version", "dotnet-version")
FLOATING_VERSION = re.compile(r"(?:latest|\d+\.x|\*|x)$", re.I)
MATRIX_REF = re.compile(r"""\$\{\{\s*matrix(?:\.([\w-]+)|\[['"]([\w-]+)['"]\])\s*\}\}""")
FIELD = re.compile(r"""(['"]?)([\w.-]+)\1\s*:(?:\s+(.*)|$)""")
SEQUENCE_ITEM = re.compile(r"-(?:\s+|$)")
CONFIG_TOKEN = re.compile(r"""'([^']|'')*'|"(?:[^"\\]|\\.)*"|(?:^|\s+)#.*$""")
BLOCK_SCALAR = re.compile(r"[|>](?:[+-]?[1-9]?|[1-9][+-])$")
CACHE_PATHS = {
    "npm": (".npm",), "yarn": (".cache/yarn", ".yarn/cache"),
    "pnpm": (".pnpm-store", "pnpm/store"), "pip": (".cache/pip", "library/caches/pip"),
    "poetry": (".cache/pypoetry",), "bundle": ("vendor/bundle",),
    "cargo": (".cargo/registry",), "go": ("go/pkg/mod",),
}


@dataclass(frozen=True)
class Field:
    value: str = ""
    line: int = 0
    body: tuple = ()

    def text(self):
        return dedent("\n".join(line for _, line in self.body)).strip()

    def signature(self):
        return scalar(self.value), self.text()


EMPTY = Field()


def read_text(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def rel(root, path):
    return os.path.relpath(path, root).replace(os.sep, "/")


def discover(root):
    found = []
    workflow_root = os.path.join(root, WORKFLOW_DIR)
    if os.path.isdir(workflow_root):
        for name in sorted(os.listdir(workflow_root)):
            path = os.path.join(workflow_root, name)
            if name.endswith((".yml", ".yaml")) and os.path.isfile(path):
                found.append((path, "github-actions"))
    for relative, kind in CI_FILES:
        path = os.path.join(root, relative)
        if os.path.isfile(path):
            found.append((path, kind))
    return found


def without_comment(value):
    for token in CONFIG_TOKEN.finditer(value):
        if token.group().lstrip().startswith("#"):
            return value[:token.start()].rstrip()
    return value.rstrip()


def scalar(value):
    if len(value) >= 2 and value[0] in "'\"" and value[-1] == value[0]:
        return value[1:-1]
    return value


def block_entries(lines, pattern):
    """Find direct keys or list items in the workflow blocks inspected here."""
    entries = []
    indent = min((len(raw) - len(raw.lstrip()) for _, raw in lines
                  if raw.strip() and not raw.lstrip().startswith("#")), default=0)
    for offset, (number, raw) in enumerate(lines):
        stripped = raw.lstrip()
        if len(raw) - len(stripped) == indent and (match := pattern.match(without_comment(stripped))):
            entries.append((offset, number, raw, match))
    for index, (offset, number, raw, match) in enumerate(entries):
        end = entries[index + 1][0] if index + 1 < len(entries) else len(lines)
        yield number, raw, match, lines[offset + 1:end]


def mapping(lines):
    return {match[2]: Field(match[3] or "", number, tuple(body))
            for number, _, match, body in block_entries(lines, FIELD)}


def sequence(field):
    for number, raw, match, body in block_entries(field.body, SEQUENCE_ITEM):
        start = len(raw) - len(raw.lstrip()) + match.end()
        yield [(number, " " * start + raw[start:]), *body]


def list_values(field):
    if field.value.startswith("[") and field.value.endswith("]"):
        return [scalar(item.strip()) for item in field.value[1:-1].split(",") if item.strip()]
    return [scalar(without_comment(item[0][1].strip())) for item in sequence(field)]


def command_text(field):
    if not BLOCK_SCALAR.fullmatch(field.value):
        return scalar(field.value)
    command = field.text()
    if field.value.startswith(">"):
        command = re.sub(r"(?<=\S)\n(?=\S)", " ", command)
    return command


def version_evidence(scan, key, field, axes):
    value = scalar(field.value)
    match = MATRIX_REF.fullmatch(value)
    if match:
        values = list_values(axes.get(match[1] or match[2], EMPTY))
    else:
        values = list_values(field)
        if not values and value and not value.startswith("${{"):
            values = [value]
    values = list(dict.fromkeys(values))
    evidence = {"file": scan["file"], "line": field.line, "key": key}
    if len(values) >= 3:
        scan["matrices"].append({**evidence, "versions": values, "count": len(values)})
    for value in values:
        if FLOATING_VERSION.fullmatch(value):
            scan["floating_versions"].append({**evidence, "value": value})


def cache_tools(action, inputs):
    cache = scalar(inputs.get("cache", EMPTY).value).lower()
    if action in {"actions/setup-node", "actions/setup-python", "actions/setup-java"}:
        return {cache} if cache in CACHE_PATHS else set()
    if action == "actions/setup-go" and cache == "true":
        return {"go"}
    if action == "ruby/setup-ruby" and scalar(inputs.get("bundler-cache", EMPTY).value).lower() == "true":
        return {"bundle"}
    if action in {"actions/cache", "actions/cache/restore"}:
        paths = command_text(inputs.get("path", EMPTY)).lower()
        return {tool for tool, markers in CACHE_PATHS.items()
                if any(re.search(rf"(?:^|[/\\\s]){re.escape(marker)}(?:$|[/\\\s*])", paths) for marker in markers)}
    return set()


def workflow_triggers(event, concurrency):
    events = set(mapping(event.body)) | set(list_values(event)) | {scalar(event.value)}
    return {"push": "push" in events, "pull_request": "pull_request" in events,
            "cancel_in_progress": bool(concurrency.get("group", EMPTY).value)
            and scalar(concurrency.get("cancel-in-progress", EMPTY).value).lower() == "true"}


def record_installs(scan, run, command, caches, condition):
    tools = {next(group for group in match.groups() if group) for match in INSTALL.finditer(command.lower())}
    if not tools:
        return
    covered = set().union(*(cached for cached, when in caches if when in {condition, EMPTY.signature()}))
    hit = {"file": scan["file"], "line": run.line, "text": command}
    scan["installs"].append(hit)
    if tools - covered:
        scan["_uncached"].append(hit)


def scan_github(scan, lines):
    workflow = mapping(lines)
    event = workflow.get("on", EMPTY)
    scan["triggers"] = workflow_triggers(event, mapping(workflow.get("concurrency", EMPTY).body))
    workflow_defaults = mapping(mapping(workflow.get("defaults", EMPTY).body).get("run", EMPTY).body)
    workflow_context = (event.signature(), workflow.get("env", EMPTY).signature())
    for name, job_field in mapping(workflow.get("jobs", EMPTY).body).items():
        job = mapping(job_field.body)
        runner = job.get("runs-on", EMPTY)
        matrix = mapping(job.get("strategy", EMPTY).body).get("matrix", EMPTY)
        axes = mapping(matrix.body)
        defaults = {**workflow_defaults, **mapping(mapping(job.get("defaults", EMPTY).body).get("run", EMPTY).body)}
        job_context = (workflow_context, runner.signature(), matrix.signature(),
                       *(job.get(key, EMPTY).signature() for key in ("env", "if", "container", "services", "needs")))
        job_report = {"name": name, "line": job_field.line, "runs_on": scalar(runner.value) or None,
                      "runs": []}
        scan["jobs"].append(job_report)
        caches = []
        previous_steps = []
        for step_lines in sequence(job.get("steps", EMPTY)):
            step = mapping(step_lines)
            inputs = mapping(step.get("with", EMPTY).body)
            uses = step.get("uses", EMPTY)
            condition = step.get("if", EMPTY).signature()
            for key in VERSION_KEYS:
                if key in inputs:
                    version_evidence(scan, key, inputs[key], axes)
            tools = cache_tools(scalar(uses.value).partition("@")[0].lower(), inputs)
            if tools:
                caches.append((tools, condition))
                scan["cache_hits"].append({"file": scan["file"], "line": uses.line, "text": uses.value})
            run = step.get("run", EMPTY)
            command = command_text(run)
            if command:
                job_report["runs"].append(command)
                settings = {**defaults, **step}
                context = (job_context, tuple(previous_steps),
                           *(settings.get(key, EMPTY).signature() for key in ("working-directory", "shell", "env", "if")))
                scan["_runs"].append((command, context, {"file": scan["file"], "job": name, "line": job_field.line}))
                record_installs(scan, run, command, caches, condition)
            previous_steps.append(tuple(sorted((key, field.signature()) for key, field in step.items()
                                               if key not in {"name", "id"})))


def scan_generic(scan, lines):
    for index, line in enumerate(lines, 1):
        stripped = line.strip()
        lower = line.lower()
        hit = {"file": scan["file"], "line": index, "text": stripped}
        if "actions/cache" in lower or ("cache:" in lower and any(marker in lower for marker in CACHE_MARKERS)):
            scan["cache_hits"].append(hit)
        if INSTALL.search(lower):
            scan["installs"].append(hit)
        field = FIELD.match(without_comment(stripped))
        if field and field[2] in VERSION_KEYS and field[3]:
            version_evidence(scan, field[2], Field(field[3], index), {})
    if not scan["cache_hits"]:
        scan["_uncached"].extend(scan["installs"][:1])


def scan_file(root, path, kind):
    lines = read_text(path).splitlines()
    scan = {
        "file": rel(root, path),
        "kind": kind,
        "jobs": [],
        "matrices": [],
        "floating_versions": [],
        "cache_hits": [],
        "installs": [],
        "triggers": {"push": False, "pull_request": False, "cancel_in_progress": False},
        "_runs": [],
        "_uncached": [],
    }
    if kind == "github-actions":
        scan_github(scan, list(enumerate(lines, 1)))
    else:
        scan_generic(scan, lines)
    return scan


def duplicate_runs(scans):
    owners = {}
    for scan in scans:
        for command, context, place in scan["_runs"]:
            owners.setdefault((command, context), []).append(place)
    duplicates = []
    for (command, _), places in owners.items():
        unique_jobs = {(item["file"], item["job"]) for item in places}
        if len(unique_jobs) >= 2:
            duplicates.append({"command": command, "jobs": places})
    return duplicates


def findings_for(scans, duplicates):
    findings = []
    if not scans:
        findings.append({
            "id": "missing-ci",
            "priority": "P1",
            "file": ".",
            "line": 1,
            "note": "No CI/CD workflow or pipeline file is present.",
        })
        return findings
    for scan in scans:
        for hit in scan["_uncached"]:
            findings.append({
                "id": "missing-cache",
                "priority": "P1",
                "file": hit["file"],
                "line": hit["line"],
                "note": "Dependency install runs with no matching cache.",
            })
        for matrix in scan["matrices"]:
            findings.append({
                "id": "version-matrix",
                "priority": "P1",
                "file": matrix["file"],
                "line": matrix["line"],
                "note": f"{matrix['key']} runs {matrix['count']} versions: {', '.join(matrix['versions'])}.",
            })
        for item in scan["floating_versions"]:
            findings.append({
                "id": "floating-version",
                "priority": "P2",
                "file": item["file"],
                "line": item["line"],
                "note": f"{item['key']} is unpinned ({item['value']}).",
            })
        triggers = scan["triggers"]
        if scan["kind"] == "github-actions" and triggers["push"] and triggers["pull_request"] and not triggers["cancel_in_progress"]:
            findings.append({
                "id": "duplicate-triggers",
                "priority": "P1",
                "file": scan["file"],
                "line": 1,
                "note": "push and pull_request both run with no cancel-in-progress.",
            })
    for item in duplicates:
        first = item["jobs"][0]
        findings.append({
            "id": "duplicate-jobs",
            "priority": "P1",
            "file": first["file"],
            "line": first["line"],
            "note": f"Multiple jobs run the same command: {item['command']}.",
        })
    return findings


def inspect(root):
    scans = [scan_file(root, path, kind) for path, kind in discover(root)]
    duplicates = duplicate_runs(scans)
    public_scans = []
    for scan in scans:
        public_scans.append({key: value for key, value in scan.items() if not key.startswith("_")})
    return {
        "files": [{"path": scan["file"], "kind": scan["kind"]} for scan in scans],
        "scans": public_scans,
        "duplicate_runs": duplicates,
        "findings": findings_for(scans, duplicates),
    }


def main():
    path = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
    if not os.path.isdir(path):
        print(json.dumps({"error": f"not a directory: {path}"}))
        return 2
    print(json.dumps(inspect(path), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
