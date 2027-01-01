#!/usr/bin/env python3
"""Package checks for spec-workflow."""

from __future__ import annotations

import ast
import json
import os
import py_compile
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from spec_workflow.git_hygiene import LOCAL_SCRATCH_DIRS  # noqa: E402

TEXT_SUFFIXES = {".py", ".md", ".json", ".tmpl", ".yml", ".yaml", ".txt"}
IGNORED_DIRS = {
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".venv",
    *LOCAL_SCRATCH_DIRS,
}


def private_terms() -> tuple[str, ...]:
    return (
        "bob" + "by",
        "cavi-" + "docs",
        "cavi_" + "doc",
        "team" + "mate",
        "shared-" + "files",
        "plays " + "panel",
        "/" + "users/",
        "/" + "volumes/",
        "/" + "home/",
        ".openclaw" + "-",
        "jit" + "preview",
        "jit" + "start",
        "app" + "host",
        "front " + "door",
        "quick " + "connect",
        "fleet " + "router",
        "--api-key-" + "file",
        "--api-key-" + "sha256",
        ".pbx" + "proj",
    )


def version_manifests(root: Path = ROOT) -> list[Path]:
    import install

    adapter_manifests = [
        root / manifest
        for path in install.adapters(root).values()
        for manifest in install.read_adapter(path).get("manifests", [])
    ]
    return [
        root / "plugin.json",
        root / "compatibility" / "providers.json",
        *adapter_manifests,
    ]


def read_version(path: Path) -> str:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if path.name == "marketplace.json":
        return payload["plugins"][0]["version"]
    return payload["version"]


def read_changelog_version(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    match = re.search(r"^## \[([^\]]+)\]", text, re.MULTILINE)
    if not match:
        raise SystemExit(f"missing '## [<version>]' release heading in {path}")
    return match.group(1).strip()


def check_versions(root: Path = ROOT) -> None:
    import install

    manifests = version_manifests(root)
    versions = {path: read_version(path) for path in manifests}
    expected = versions[root / "plugin.json"]
    mismatched = {str(path.relative_to(root)): version for path, version in versions.items() if version != expected}
    if mismatched:
        raise SystemExit(f"version mismatch: {mismatched}")

    changelog = root / "CHANGELOG.md"
    if changelog.is_file():
        changelog_version = read_changelog_version(changelog)
        if changelog_version != expected:
            raise SystemExit(
                f"CHANGELOG.md top release version {changelog_version!r} does not match plugin.json version {expected!r}"
            )

    security_md = root / "SECURITY.md"
    if security_md.is_file():
        version_parts = expected.split(".")
        if len(version_parts) >= 2:
            expected_series = f"{version_parts[0]}.{version_parts[1]}.x"
            security_text = security_md.read_text(encoding="utf-8")
            if not re.search(rf"\|\s*{re.escape(expected_series)}\s*\|\s*Yes\s*\|", security_text):
                raise SystemExit(
                    f"SECURITY.md does not list current supported series {expected_series!r} as supported"
                )

    compat = json.loads((root / "compatibility" / "providers.json").read_text(encoding="utf-8"))
    for provider, descriptor in install.adapters(root).items():
        if provider not in compat["providers"]:
            raise SystemExit(f"undocumented provider: {provider}")
        adapter = install.read_adapter(descriptor)
        for source in adapter.get("files", {}):
            if not (root / source).exists():
                raise SystemExit(f"missing adapter file for {provider}: {source}")

    semver_drift: list[str] = []
    semver_re = re.compile(r"(?<![\w./-])v?(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)(?![\w.])")
    for folder in ("providers", "skills"):
        folder_path = root / folder
        if not folder_path.is_dir():
            continue
        for md_path in sorted(folder_path.rglob("*.md")):
            rel_parts = md_path.relative_to(root).parts
            if any(part in IGNORED_DIRS for part in rel_parts):
                continue
            text = md_path.read_text(encoding="utf-8", errors="replace")
            for match in semver_re.finditer(text):
                found_ver = match.group(1)
                if found_ver != expected:
                    semver_drift.append(f"{md_path.relative_to(root)}: {found_ver!r} != {expected!r}")
    if semver_drift:
        raise SystemExit("hardcoded semver drift in docs:\n" + "\n".join(semver_drift))


def _parse_frontmatter(path: Path) -> dict[str, str]:
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise SystemExit(f"missing YAML frontmatter opening in {path}")
    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        raise SystemExit(f"unclosed YAML frontmatter in {path}")
    fields: dict[str, str] = {}
    for line in lines[1:end_idx]:
        if not line.strip():
            continue
        if ":" not in line:
            raise SystemExit(f"invalid frontmatter line in {path}: {line}")
        key, value = line.split(":", 1)
        fields[key.strip()] = value.strip()
    return fields


def check_frontmatter(root: Path = ROOT) -> None:
    import install

    skill_md = root / "skills" / "spec-workflow" / "SKILL.md"
    fields = _parse_frontmatter(skill_md)
    if fields.get("name") != "spec-workflow":
        raise SystemExit(f"unexpected skill name in {skill_md}: {fields.get('name')!r}")
    desc_raw = fields.get("description", "")
    desc = desc_raw.strip().strip('"').strip("'")
    if not desc.startswith("Use when ") or len(desc) >= 160:
        raise SystemExit(f"invalid skill description in {skill_md}: must start with 'Use when ' and be < 160 chars")
    if not fields.get("compatibility"):
        raise SystemExit(f"missing runtime requirements in {skill_md}")

    command_dirs = {
        directory
        for path in install.adapters(root).values()
        if (directory := install.command_directory(root, install.read_adapter(path)))
    }
    for cmd_dir_rel in sorted(command_dirs):
        cmd_dir = root / cmd_dir_rel
        if not cmd_dir.is_dir():
            raise SystemExit(f"missing command directory: {cmd_dir}")
        for cmd_md in sorted(cmd_dir.glob("*.md")):
            cmd_fields = _parse_frontmatter(cmd_md)
            if not cmd_fields.get("description"):
                raise SystemExit(f"missing description in command frontmatter: {cmd_md}")


def _strip_fenced_and_inline_code(text: str) -> str:
    unfenced: list[str] = []
    fence_char: str | None = None
    fence_len = 0
    for line in text.splitlines():
        stripped = line.lstrip()
        match = re.match(r"^(`{3,}|~{3,})(.*)$", stripped)
        if fence_char is None:
            if match:
                fence_char = match.group(1)[0]
                fence_len = len(match.group(1))
                continue
            unfenced.append(line)
        else:
            if (
                match
                and match.group(1)[0] == fence_char
                and len(match.group(1)) >= fence_len
                and not match.group(2).strip()
            ):
                fence_char = None
                fence_len = 0
    body = "\n".join(unfenced)
    return re.sub(r"`[^`]+`", "", body)


def check_markdown_links(root: Path = ROOT) -> None:
    broken: list[str] = []
    root_resolved = root.resolve()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS)
        for filename in sorted(filenames):
            if not filename.endswith(".md"):
                continue
            md_path = Path(dirpath) / filename
            cleaned = _strip_fenced_and_inline_code(md_path.read_text(encoding="utf-8", errors="replace"))
            for match in re.finditer(r"\[[^\]]+\]\(([^)]+)\)", cleaned):
                target = match.group(1).strip()
                if not target or target.startswith(("#", "http://", "https://", "mailto:")):
                    continue
                target_path_str = target.split("#", 1)[0].strip()
                if not target_path_str:
                    continue
                resolved = (md_path.parent / target_path_str).resolve()
                if not resolved.is_relative_to(root_resolved) or not resolved.exists():
                    broken.append(f"{md_path.relative_to(root)} -> {target}")
    if broken:
        raise SystemExit("broken markdown links:\n" + "\n".join(broken))


def check_private_terms(root: Path = ROOT) -> None:
    hits: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS)
        for filename in sorted(filenames):
            path = Path(dirpath) / filename
            if path.suffix not in TEXT_SUFFIXES or not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace").lower()
            for term in private_terms():
                if term in text:
                    hits.append(f"{path.relative_to(root)}: {term}")
    if hits:
        raise SystemExit("private terms found:\n" + "\n".join(hits))


def check_no_symlinks(root: Path = ROOT) -> None:
    symlinks: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        kept_dirs: list[str] = []
        for dirname in sorted(dirnames):
            if dirname in IGNORED_DIRS:
                continue
            candidate = Path(dirpath) / dirname
            if candidate.is_symlink():
                symlinks.append(str(candidate.relative_to(root)))
            else:
                kept_dirs.append(dirname)
        dirnames[:] = kept_dirs
        for filename in sorted(filenames):
            candidate = Path(dirpath) / filename
            if candidate.is_symlink():
                symlinks.append(str(candidate.relative_to(root)))
    if symlinks:
        raise SystemExit("symlinks found in repository:\n" + "\n".join(symlinks))


def _extract_dict_str_keys(node: ast.AST) -> set[str]:
    if not isinstance(node, ast.Dict):
        return set()
    keys: set[str] = set()
    for key in node.keys:
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            keys.add(key.value)
    return keys


def _call_func_name(call_node: ast.Call) -> str | None:
    if isinstance(call_node.func, ast.Name):
        return call_node.func.id
    if isinstance(call_node.func, ast.Attribute):
        return call_node.func.attr
    return None


def check_templates(root: Path = ROOT) -> None:
    templates_dir = root / "assets" / "templates"
    cli_path = root / "scripts" / "spec_cli.py"
    pkg_dir = root / "scripts" / "spec_workflow"
    if not templates_dir.is_dir():
        raise SystemExit(f"missing templates directory: {templates_dir}")
    if not cli_path.is_file():
        raise SystemExit(f"missing CLI module: {cli_path}")

    source_paths: list[Path] = [cli_path]
    if pkg_dir.is_dir():
        source_paths.extend(sorted(p for p in pkg_dir.glob("*.py") if p.is_file()))

    trees = [
        (src_path, ast.parse(src_path.read_text(encoding="utf-8"), filename=str(src_path)))
        for src_path in source_paths
    ]
    context_builders: dict[str, set[str]] = {}
    module_dicts: dict[str, set[str]] = {}
    for _src_path, tree in trees:
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name.startswith("build_") and node.name.endswith("_context"):
                builder_keys: set[str] = set()
                for child in ast.walk(node):
                    if isinstance(child, ast.Return) and child.value is not None:
                        builder_keys.update(_extract_dict_str_keys(child.value))
                if builder_keys:
                    context_builders[node.name] = builder_keys
            elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                if isinstance(node.value, ast.Dict):
                    module_dicts[node.targets[0].id] = _extract_dict_str_keys(node.value)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and isinstance(node.value, ast.Dict):
                module_dicts[node.target.id] = _extract_dict_str_keys(node.value)

    template_keys: dict[str, set[str]] = {}
    for _src_path, tree in trees:
        for func in [n for n in tree.body if isinstance(n, ast.FunctionDef)]:
            local_dicts: dict[str, set[str]] = dict(module_dicts)
            for child in ast.walk(func):
                assign_target: ast.Name | None = None
                assign_value: ast.AST | None = None
                if isinstance(child, ast.Assign) and len(child.targets) == 1 and isinstance(child.targets[0], ast.Name):
                    assign_target = child.targets[0]
                    assign_value = child.value
                elif isinstance(child, ast.AnnAssign) and isinstance(child.target, ast.Name) and child.value is not None:
                    assign_target = child.target
                    assign_value = child.value
                if assign_target is not None and assign_value is not None:
                    var_name = assign_target.id
                    if isinstance(assign_value, ast.Dict):
                        local_dicts[var_name] = _extract_dict_str_keys(assign_value)
                    elif isinstance(assign_value, ast.Call):
                        callee = _call_func_name(assign_value)
                        if callee in context_builders:
                            local_dicts[var_name] = set(context_builders[callee])
            for child in ast.walk(func):
                if (
                    isinstance(child, ast.Call)
                    and _call_func_name(child) == "render_template"
                    and len(child.args) >= 2
                    and isinstance(child.args[0], ast.Constant)
                    and isinstance(child.args[0].value, str)
                ):
                    tmpl_name = child.args[0].value
                    ctx_arg = child.args[1]
                    keys: set[str] = set()
                    if isinstance(ctx_arg, ast.Dict):
                        keys = _extract_dict_str_keys(ctx_arg)
                    elif isinstance(ctx_arg, ast.Name):
                        keys = local_dicts.get(ctx_arg.id, set())
                    elif isinstance(ctx_arg, ast.Call):
                        callee = _call_func_name(ctx_arg)
                        if callee in context_builders:
                            keys = set(context_builders[callee])
                    if keys:
                        template_keys.setdefault(tmpl_name, set()).update(keys)

    tmpl_files = sorted(templates_dir.glob("*.tmpl"))
    if not tmpl_files:
        raise SystemExit(f"no templates found in {templates_dir}")

    missing_errors: list[str] = []
    for tmpl_name in sorted(template_keys):
        if not (templates_dir / tmpl_name).is_file():
            missing_errors.append(f"referenced template missing: {tmpl_name}")

    for tmpl_path in tmpl_files:
        placeholders = set(re.findall(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", tmpl_path.read_text(encoding="utf-8")))
        supplied = template_keys.get(tmpl_path.name)
        if supplied is None:
            missing_errors.append(f"template not rendered by scripts/spec_cli.py or scripts/spec_workflow/*.py: {tmpl_path.name}")
            continue
        unknown = sorted(placeholders - supplied)
        if unknown:
            missing_errors.append(f"{tmpl_path.name}: unprovided placeholders {unknown}")
        unused = sorted(supplied - placeholders)
        if unused:
            missing_errors.append(f"{tmpl_path.name}: unused supplied keys {unused}")

    if missing_errors:
        raise SystemExit("template placeholder alignment errors:\n" + "\n".join(missing_errors))


_PEP585_BUILTINS = {"tuple", "list", "dict", "set", "frozenset", "type"}


def _has_future_annotations(tree: ast.Module) -> bool:
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            if any(alias.name == "annotations" for alias in node.names):
                return True
    return False


def _annotation_uses_pep604_or_585(ann: ast.AST | None) -> bool:
    if ann is None:
        return False
    for sub in ast.walk(ann):
        if isinstance(sub, ast.BinOp) and isinstance(sub.op, ast.BitOr):
            return True
        if isinstance(sub, ast.Subscript) and isinstance(sub.value, ast.Name) and sub.value.id in _PEP585_BUILTINS:
            return True
    return False


def _iter_annotation_nodes(tree: ast.Module) -> list[ast.AST]:
    nodes: list[ast.AST] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.returns is not None:
                nodes.append(node.returns)
            for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs):
                if arg.annotation is not None:
                    nodes.append(arg.annotation)
            if node.args.vararg is not None and node.args.vararg.annotation is not None:
                nodes.append(node.args.vararg.annotation)
            if node.args.kwarg is not None and node.args.kwarg.annotation is not None:
                nodes.append(node.args.kwarg.annotation)
        elif isinstance(node, ast.AnnAssign):
            nodes.append(node.annotation)
    return nodes


def _check_python39_compat(tree: ast.Module, py_file: Path) -> None:
    has_future = _has_future_annotations(tree)
    for ann in _iter_annotation_nodes(tree):
        if _annotation_uses_pep604_or_585(ann) and not has_future:
            raise SystemExit(
                f"missing 'from __future__ import annotations' in {py_file} (uses PEP 604/585 annotations)"
            )
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id == "zip":
                if any(kw.arg == "strict" for kw in node.keywords):
                    raise SystemExit(f"Python 3.10+ zip(strict=...) is banned in {py_file}")
            if (isinstance(func, ast.Name) and func.id == "dataclass") or (
                isinstance(func, ast.Attribute) and func.attr == "dataclass"
            ):
                if any(kw.arg in {"slots", "kw_only"} for kw in node.keywords):
                    raise SystemExit(f"Python 3.10+ @dataclass(slots=/kw_only=) is banned in {py_file}")
            if isinstance(func, ast.Name) and func.id in {"isinstance", "issubclass"} and len(node.args) >= 2:
                for sub in ast.walk(node.args[1]):
                    if isinstance(sub, ast.BinOp) and isinstance(sub.op, ast.BitOr):
                        raise SystemExit(f"Python 3.10+ {func.id}(..., A | B) is banned in {py_file}")


def check_py_compile(root: Path = ROOT) -> None:
    py_files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS)
        for filename in sorted(filenames):
            if filename.endswith(".py"):
                py_files.append(Path(dirpath) / filename)
    if not py_files:
        raise SystemExit("no Python files found to compile")
    for py_file in py_files:
        src = py_file.read_text(encoding="utf-8")
        try:
            tree = ast.parse(src, filename=str(py_file), feature_version=(3, 9))
        except SyntaxError as exc:
            raise SystemExit(f"Python 3.9 syntax error in {py_file}: {exc}") from exc
        _check_python39_compat(tree, py_file)
        try:
            py_compile.compile(str(py_file), doraise=True)
        except py_compile.PyCompileError as exc:
            raise SystemExit(f"py_compile failed for {py_file}: {exc}") from exc


def main() -> int:
    if not (ROOT / "CHANGELOG.md").is_file():
        raise SystemExit("missing CHANGELOG.md at repository root")
    check_versions()
    check_templates()
    check_frontmatter()
    check_markdown_links()
    check_private_terms()
    check_no_symlinks()
    check_py_compile()
    suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"), pattern="test_*.py")
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    if not result.wasSuccessful():
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
