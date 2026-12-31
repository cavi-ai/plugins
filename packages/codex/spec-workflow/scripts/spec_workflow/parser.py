"""Markdown, analysis blueprint, spec, validation, and scope-pattern parsing."""

from __future__ import annotations

import posixpath
import re
from pathlib import Path
from typing import Any

from .io_lock import (
    COMPLETION_SECTIONS,
    DEFAULT_CONSTRAINTS,
    EXECUTION_MODES,
    IMPLEMENT_CATEGORY_VALUES,
    SECTION_KEY_MAP,
    clean_inline_markdown,
    dedupe_preserve_order,
    markdown_bullets,
    markdown_checklist,
    normalize_heading_key,
    slugify,
    title_case_from_slug,
)

SEMANTIC_STOPWORDS = {
    "a",
    "add",
    "an",
    "and",
    "analysis",
    "app",
    "application",
    "adoption",
    "be",
    "becomes",
    "biggest",
    "by",
    "comprehensive",
    "complete",
    "completed",
    "create",
    "for",
    "feature",
    "features",
    "fix",
    "fragile",
    "from",
    "gap",
    "improve",
    "important",
    "in",
    "into",
    "is",
    "layout",
    "make",
    "model",
    "must",
    "of",
    "on",
    "or",
    "overview",
    "phase",
    "plan",
    "polish",
    "priority",
    "review",
    "section",
    "show",
    "shows",
    "single",
    "standard",
    "strategic",
    "support",
    "that",
    "the",
    "this",
    "to",
    "workstream",
}

SEMANTIC_GENERIC_PHRASES = (
    "feature overview",
    "comprehensive analysis",
)

TOKEN_NORMALIZATIONS = {
    "frontend": "ui",
    "ux": "ui",
    "cicd": "cicd",
    "ci": "cicd",
    "cd": "cicd",
}

KNOWN_FILE_EXTENSIONS = {
    "py", "pyi", "ts", "tsx", "js", "jsx", "mjs", "cjs", "mts", "cts", "json", "jsonc",
    "svelte", "vue", "astro",
    "md", "mdx", "tmpl", "yml", "yaml", "toml", "ini", "cfg", "conf", "env", "ron", "kdl",
    "sh", "bash", "zsh", "ps1", "bat", "cmd",
    "rs", "go", "java", "kt", "kts", "scala", "c", "cc", "cpp", "cxx", "h", "hpp", "cs",
    "rb", "php", "ex", "exs", "swift", "dart", "lua", "pl", "r", "sol", "zig", "gleam",
    "html", "htm", "css", "scss", "sass", "less", "svg", "xml",
    "sql", "graphql", "gql", "proto", "prisma", "tf", "tfvars", "hcl",
    "unity", "pbxproj", "wgsl", "hlsl", "glsl", "metal", "nix", "bzl", "bazel", "cmake", "mk",
    "ipynb", "wasm",
    "txt", "csv", "tsv", "lock", "db", "sqlite", "sqlite3",
}

KNOWN_EXACT_FILENAMES = {
    ".gitignore", ".gitattributes", ".editorconfig", ".npmrc", ".nvmrc", ".dockerignore",
    ".env", ".env.example", "Dockerfile", "Makefile", "Justfile", "Procfile",
    "README", "LICENSE", "NOTICE", "CHANGELOG", "SECURITY",
    "README.md", "CHANGELOG.md", "SECURITY.md", "plugin.json", "gemini-extension.json",
}

REPO_PATH_PREFIXES = (
    "scripts", "schemas", "providers", "skills", "compatibility",
    "crates", "packages", "assets", "references", "tests",
    "src", "docs", "server", "public", "dist",
)

_HIDDEN_ROOT = r"\.[A-Za-z0-9][A-Za-z0-9._-]*"

BACKEND_SRC_SUFFIXES = (
    ".py", ".pyi", ".rs", ".go", ".java", ".kt", ".c", ".cc", ".cpp",
    ".h", ".hpp", ".cs", ".rb", ".php", ".ex", ".exs", ".sql", ".sh",
    ".toml", ".yaml", ".yml",
)

BACKEND_LANG_SRC_SUFFIXES = (
    ".py", ".pyi", ".rs", ".go", ".java", ".kt", ".cs", ".rb", ".php", ".ex", ".exs",
)

COMMON_BARE_SYMBOLS = {
    "main", "run", "write_text", "read_text", "replace", "open", "close",
    "get", "set", "exists", "mkdir", "split", "join", "format", "append",
    "extend", "keys", "values", "items", "update", "parse", "load", "save",
    "init", "strip", "lower", "upper", "read", "write", "unlink", "resolve",
}


def iter_unfenced_lines(text: str) -> list[tuple[int, str]]:
    unfenced: list[tuple[int, str]] = []
    fence_char: str | None = None
    fence_len = 0
    for index, line in enumerate(text.splitlines()):
        stripped = line.lstrip()
        fence_match = re.match(r"^(`{3,}|~{3,})(.*)$", stripped)
        if fence_char is None:
            if fence_match:
                fence_char = fence_match.group(1)[0]
                fence_len = len(fence_match.group(1))
                continue
            unfenced.append((index, line))
        else:
            if (
                fence_match
                and fence_match.group(1)[0] == fence_char
                and len(fence_match.group(1)) >= fence_len
                and not fence_match.group(2).strip()
            ):
                fence_char = None
                fence_len = 0
    return unfenced


def first_heading_title(text: str) -> str | None:
    for _index, line in iter_unfenced_lines(text):
        match = re.match(r"^#\s+(.+?)\s*$", line)
        if match:
            return clean_inline_markdown(match.group(1))
    return None


def parse_markdown_sections(text: str) -> list[dict[str, Any]]:
    lines = text.splitlines()
    headings: list[dict[str, Any]] = []
    for index, line in iter_unfenced_lines(text):
        match = re.match(r"^(#{1,6})\s+(.+?)\s*$", line)
        if match:
            headings.append(
                {
                    "line": index,
                    "level": len(match.group(1)),
                    "title": clean_inline_markdown(match.group(2)),
                }
            )
    sections: list[dict[str, Any]] = []
    for idx, heading in enumerate(headings):
        start = heading["line"] + 1
        end = headings[idx + 1]["line"] if idx + 1 < len(headings) else len(lines)
        content = "\n".join(lines[start:end]).strip()
        sections.append(
            {
                "level": heading["level"],
                "title": heading["title"],
                "content": content,
            }
        )
    return sections


def stated_reason(summary: str, heading: str, fallback: str) -> str:
    if summary and normalize_heading_key(summary) != normalize_heading_key(heading):
        return summary
    return fallback


def summarize_text(text: str, fallback: str) -> str:
    paragraphs: list[str] = []
    current: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            if current:
                paragraphs.append(" ".join(current).strip())
                current = []
            continue
        if line.startswith(("- ", "* ", "|")) or re.match(r"^\d+\.\s+", line):
            continue
        current.append(clean_inline_markdown(line))
    if current:
        paragraphs.append(" ".join(current).strip())
    for paragraph in paragraphs:
        if paragraph:
            return paragraph
    return fallback


def extract_bullets(text: str) -> list[str]:
    bullets: list[str] = []
    current: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        bullet_match = re.match(r"^\s*(?:[-*]|\d+\.)\s+(.+?)\s*$", line)
        if bullet_match:
            if current:
                bullets.append(clean_inline_markdown(" ".join(current)))
            item = re.sub(r"^\[(?: |x|X)\]\s*", "", bullet_match.group(1).strip())
            current = [item]
            continue
        if current and raw_line.startswith(("  ", "\t")):
            current.append(raw_line.strip())
            continue
        if current:
            bullets.append(clean_inline_markdown(" ".join(current)))
            current = []
    if current:
        bullets.append(clean_inline_markdown(" ".join(current)))
    return [item for item in bullets if item]


def _normalize_file_candidate(raw: str) -> str:
    candidate = raw.strip().replace("\\", "/")
    while candidate and candidate[-1] in ",:;!?)]}":
        candidate = candidate[:-1]
    while candidate.endswith(".") and not (
        candidate in (".", "..") or candidate.endswith(("/.", "/.."))
    ):
        candidate = candidate[:-1]
    if not candidate:
        return ""
    if candidate.startswith(("http://", "https://", "mailto:", "file:", "#", "-", "/")) or ":" in candidate:
        return candidate
    raw_parts = [p for p in candidate.split("/") if p and p != "."]
    saw_glob = False
    for part in raw_parts:
        if _is_glob_pattern(part):
            saw_glob = True
        elif part == ".." and saw_glob:
            return ""
    had_trailing_slash = (
        candidate.endswith("/")
        or candidate.endswith("/.")
        or candidate.endswith("/..")
        or candidate == ".."
    )
    norm = posixpath.normpath(candidate)
    if norm in ("", ".") or norm == ".." or norm.startswith("../"):
        return ""
    if had_trailing_slash:
        return norm + "/"
    return norm


def _is_valid_file_candidate(candidate: str, *, explicit: bool = False, allow_custom_ext: bool = False) -> bool:
    if not candidate or any(ch.isspace() for ch in candidate):
        return False
    if candidate.startswith(("http://", "https://", "mailto:", "file:", "#", "-", "/")):
        return False
    if any(ch in candidate for ch in ("|", "<", ">", "(", ")", "=", "'", '"', ":")):
        return False
    if re.fullmatch(r"v?\d+(?:\.\d+)+", candidate, re.IGNORECASE):
        return False
    if "/" in candidate:
        parts = [part for part in candidate.split("/") if part]
        if not parts or any(part in (".", "..") for part in parts):
            return False
        if not all(re.fullmatch(r"[A-Za-z0-9._@+*?\[\]-]+", part) for part in parts):
            return False
        known_root = parts[0] in REPO_PATH_PREFIXES or re.fullmatch(_HIDDEN_ROOT, parts[0]) is not None
        if candidate.endswith("/"):
            return known_root or (
                len(parts) >= 2 and re.fullmatch(r"\.?[A-Za-z0-9][A-Za-z0-9._-]*", parts[0]) is not None
            ) or (explicit and re.fullmatch(r"\.?[A-Za-z0-9][A-Za-z0-9._-]*", parts[0]) is not None)
        if "*" in candidate:
            return known_root or len(parts) >= 2
        tail = parts[-1]
        if re.fullmatch(r"v?\d+(?:\.\d+)*", tail, re.IGNORECASE):
            return False
        if tail in KNOWN_EXACT_FILENAMES:
            return True
        if "." in tail and not tail.startswith("."):
            stem, ext = tail.rsplit(".", 1)
            if stem and re.fullmatch(r"[A-Za-z][A-Za-z0-9_+-]{0,15}", ext):
                return True
        if tail.startswith(".") and len(tail) > 1 and re.fullmatch(r"\.[A-Za-z0-9][A-Za-z0-9._-]*", tail):
            return True
        return known_root or (explicit and len(parts) >= 2)
    if "*" in candidate:
        return False
    if candidate in KNOWN_EXACT_FILENAMES:
        return True
    if candidate.startswith("."):
        if allow_custom_ext and len(candidate) > 1:
            return re.fullmatch(r"\.[A-Za-z0-9][A-Za-z0-9._-]*", candidate) is not None
        return False
    if "." not in candidate:
        return False
    stem, ext = candidate.rsplit(".", 1)
    if not stem or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", stem) is None:
        return False
    if allow_custom_ext:
        return re.fullmatch(r"[A-Za-z][A-Za-z0-9_+-]{0,15}", ext) is not None
    return ext.lower() in KNOWN_FILE_EXTENSIONS

_URL_STRIP_RE = re.compile(
    r"(?:[A-Za-z][A-Za-z0-9+.-]*://|mailto:|\b[A-Za-z0-9._+-]+@[A-Za-z0-9.-]+:)\S+",
    re.IGNORECASE,
)

_REPO_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_/.:\x60@-])(?:\./)?(?:"
    + "|".join(re.escape(prefix) for prefix in sorted(REPO_PATH_PREFIXES, key=len, reverse=True))
    + r")/[A-Za-z0-9._/@+*?\[\]-]+"
)

_HIDDEN_PATH_RE = re.compile(
    rf"(?<![A-Za-z0-9_/.:\x60@~-])(?:\./)?{_HIDDEN_ROOT}/[A-Za-z0-9._/@+*?\[\]-]*"
)

_SLASH_PATH_WITH_EXT_RE = re.compile(
    r"(?<![A-Za-z0-9_/.:\x60@-])(?:\./)?[A-Za-z0-9_.-]+(?:/[A-Za-z0-9._@+*?\[\]-]+)+"
    r"\.[A-Za-z][A-Za-z0-9_+-]{0,15}(?![A-Za-z0-9_/*\[-])"
)

_SLASH_DIR_RE = re.compile(
    r"(?<![A-Za-z0-9_/.:\x60@~-])(?:\./)?[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9._-]+)+/"
    r"(?![A-Za-z0-9._@+*?\[\]-])"
)

_SLASH_GLOB_RE = re.compile(
    r"(?<![A-Za-z0-9_/.:\x60@~-])(?:\./)?[A-Za-z0-9][A-Za-z0-9._-]*"
    r"(?:/[A-Za-z0-9._@+?\[\]-]+)*"
    r"/[A-Za-z0-9._@+?\[\]-]*\*[A-Za-z0-9._@+*?\[\]-]*"
    r"(?:/[A-Za-z0-9._@+*?\[\]-]+)*/?(?![A-Za-z0-9_/-])"
)

_DOT_SLASH_FILE_RE = re.compile(
    r"(?<![A-Za-z0-9_/.:\x60@-])\./(?:\.[A-Za-z0-9][A-Za-z0-9._-]*|[A-Za-z0-9][A-Za-z0-9._-]*\.[A-Za-z][A-Za-z0-9_+-]{0,15})(?![A-Za-z0-9_/-])"
)

_EXACT_FILENAME_RE = re.compile(
    r"(?<![A-Za-z0-9_/.:\x60@-])(?:"
    + "|".join(re.escape(name) for name in sorted(KNOWN_EXACT_FILENAMES, key=len, reverse=True))
    + r")(?![A-Za-z0-9_/-])"
)

_BARE_EXT_RE = re.compile(
    r"(?<![A-Za-z0-9_/.:\x60@-])[A-Za-z0-9][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*\.(?:"
    + "|".join(sorted(KNOWN_FILE_EXTENSIONS, key=len, reverse=True))
    + r")(?![A-Za-z0-9_/-])",
    re.IGNORECASE,
)

_NON_FILE_MODULE_PREFIXES = {
    "os", "sys", "pathlib", "Path", "subprocess", "re", "json", "typing", "unittest", "pytest",
}

_AFFECTED_BULLET_TOKEN_RE = re.compile(
    r"^\s*(?:[-*+]\s+)?`?(\.?[A-Za-z0-9][A-Za-z0-9._-]*)`?\s*$"
)

_PROTECTED_PATH_DIRECTIVE_RE = re.compile(
    r"\b(?:do|must)\s+not\s+(?:modify|touch|edit)\b([^\r\n]*?)(?=;|[.!?](?:\s|$)|$)",
    re.IGNORECASE | re.MULTILINE,
)


def extract_file_paths(text: str) -> list[str]:
    hits: set[str] = set()
    for match in re.findall(r"`([^`\n]+)`", text):
        cleaned = match.strip().replace("\\", "/")
        had_dot_slash = cleaned.startswith("./")
        candidate = _normalize_file_candidate(match)
        if _is_valid_file_candidate(candidate, explicit=True, allow_custom_ext=had_dot_slash):
            hits.add(candidate)
    prose = _URL_STRIP_RE.sub(" ", text)
    for pattern in (
        _REPO_PATH_RE,
        _HIDDEN_PATH_RE,
        _SLASH_PATH_WITH_EXT_RE,
        _SLASH_DIR_RE,
        _SLASH_GLOB_RE,
        _DOT_SLASH_FILE_RE,
        _EXACT_FILENAME_RE,
        _BARE_EXT_RE,
    ):
        for match in pattern.finditer(prose):
            raw_hit = match.group(0)
            had_dot_slash = raw_hit.replace("\\", "/").startswith("./")
            candidate = _normalize_file_candidate(raw_hit)
            if _is_valid_file_candidate(candidate, allow_custom_ext=had_dot_slash):
                hits.add(candidate)
    return sorted(hits)


def extract_affected_files(affected_content: str) -> list[str]:
    hits: set[str] = set(extract_file_paths(affected_content))
    for line in affected_content.splitlines():
        match = _AFFECTED_BULLET_TOKEN_RE.match(line)
        if not match:
            continue
        token = match.group(1)
        if not token.startswith("."):
            if "." not in token:
                continue
            prefix = token.split(".", 1)[0]
            if prefix in _NON_FILE_MODULE_PREFIXES:
                continue
        candidate = _normalize_file_candidate(token)
        if _is_valid_file_candidate(candidate, explicit=True, allow_custom_ext=True):
            hits.add(candidate)
    return sorted(hits)


def split_bullet_title(bullet: str) -> tuple[str, str]:
    cleaned = bullet.strip()
    if ": " not in cleaned:
        return cleaned, cleaned
    prefix, detail = cleaned.split(": ", 1)
    prefix = prefix.strip()
    detail = detail.strip()
    if not prefix or not detail or len(prefix) > 80:
        return cleaned, cleaned
    lowered_prefix = prefix.lower()
    if lowered_prefix in {"http", "https", "mailto", "file", "feature", "phase", "spec", "validation"}:
        return cleaned, cleaned
    if lowered_prefix.startswith(("http://", "https://", "feature:", "phase:", "spec:", "validation:")):
        return cleaned, cleaned
    if len(prefix.split()) >= 2 or bool(extract_file_paths(prefix)):
        return prefix, cleaned
    return cleaned, cleaned


def parse_execution_section(text: str) -> tuple[str, list[str]]:
    mode: str | None = None
    dependencies: list[str] | None = None
    for _, line in iter_unfenced_lines(text):
        if not line.strip():
            continue
        raw = re.sub(r"^\s*(?:[-*+]|\d+\.)\s+", "", line)
        entry = clean_inline_markdown(raw)
        key, _, value = entry.partition(":")
        key = normalize_heading_key(key)
        value = value.strip()
        if key == "execution mode":
            candidate = value.lower()
            if candidate not in EXECUTION_MODES:
                raise SystemExit(f"Invalid Execution Mode {value!r}. Expected auto, parallel or sequential.")
            if mode is not None and mode != candidate:
                raise SystemExit("Conflicting Execution Mode declarations.")
            mode = candidate
        elif key == "depends on":
            if raw.partition(":")[2].strip() == "-":
                value = "none"
            refs = [token.strip() for token in re.split(r"[,;]", value)]
            if not value or not all(refs):
                raise SystemExit("Missing Depends On target. Use none for no dependencies.")
            if any(ref.lower() in {"none", "n/a", "-", "[]"} for ref in refs):
                if len(refs) != 1:
                    raise SystemExit("Conflicting Depends On targets.")
                refs = []
            if dependencies is not None and set(refs) != set(dependencies):
                raise SystemExit("Conflicting Depends On declarations.")
            dependencies = dedupe_preserve_order(refs)
        else:
            raise SystemExit(f"Unexpected Execution field {key!r}. Expected Execution Mode or Depends On.")
    return mode or "auto", dependencies or []


def clean_subject(title: str) -> str:
    value = re.sub(r"^(?:\d+\.\s*)", "", title).strip()
    value = re.sub(r"^phase\s+\d+\s*[:\-–—]\s*", "", value, flags=re.IGNORECASE)
    value = re.sub(r"^p\d+\s*[:\-–—]\s*", "", value, flags=re.IGNORECASE)
    return clean_inline_markdown(value)


def semantic_tokens(text: str) -> list[str]:
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    cleaned: list[str] = []
    for token in tokens:
        token = TOKEN_NORMALIZATIONS.get(token, token)
        if token in SEMANTIC_STOPWORDS:
            continue
        if len(token) <= 2 and token not in {"ui", "qa", "ci", "cd", "k8s"}:
            continue
        cleaned.append(token)
    return cleaned


def phrase_is_generic(text: str) -> bool:
    lowered = clean_inline_markdown(text).lower()
    useful_tokens = semantic_tokens(lowered)
    if len(useful_tokens) >= 3:
        return False
    if any(lowered == phrase or lowered.startswith(f"{phrase} ") for phrase in SEMANTIC_GENERIC_PHRASES):
        return True
    return len(useful_tokens) < 2


def semantic_slug_from_phrases(phrases: list[str], max_tokens: int = 5) -> str:
    selected: list[str] = []
    for phrase in phrases:
        for token in semantic_tokens(phrase):
            if token not in selected:
                selected.append(token)
            if len(selected) >= max_tokens:
                return "-".join(selected[:max_tokens])
    if not selected:
        return "implementation-handoff"
    return "-".join(selected[:max_tokens])


def feature_folder_name(analysis_slug: str, date_value: str, existing_root: Path) -> str:
    base = f"{analysis_slug}-{date_value}"
    base_path = existing_root / base
    if not base_path.exists() and not base_path.is_symlink():
        return base
    for index in range(1, 100):
        candidate = f"{base}-{index:02d}"
        candidate_path = existing_root / candidate
        if not candidate_path.exists() and not candidate_path.is_symlink():
            return candidate
    raise RuntimeError("Unable to allocate a unique feature folder name.")

FALLBACK_AREAS = (
    "Primary product workflow touched by the source analysis",
    "Adjacent state, documentation, and verification paths",
)

AREA_RULES = (
    (("chat", "message", "stream"), (
        "Chat request/response flow",
        "Conversation UI and loading states",
        "Backend connector or proxy behavior for message delivery",
    )),
    (("rate limit", "login", "csrf", "body size", "security", "auth"), (
        "Session and request-validation middleware",
        "Authentication or login request handling",
        "Security and abuse-prevention controls",
    )),
    (("color", "contrast", "theme", "dark mode", "wcag"), (
        "Design tokens and theme variables",
        "Accessible text color pairings",
        "Login and workspace theme entry points",
    )),
    (("play", "workflow", "run", "approval"), (
        "Workflow run orchestration",
        "Run status presentation",
        "Review and approval UX around generated work",
    )),
    (("storage", "persist", "sync", "export", "import"), (
        "Workspace persistence and storage adapters",
        "Cross-session or cross-tab synchronization behavior",
        "Import/export or recovery workflows",
    )),
)

BASE_RISKS = (
    "Changes in this scope must stay aligned with adjacent specs to avoid conflicting implementation sequences.",
    "Update tests and validation artifacts as part of the same work so tracker state does not drift from reality.",
)

RISK_RULES = (
    (("security", "login", "csrf", "auth", "session"), (
        "Security-sensitive paths require explicit abuse, privacy, and request-integrity review before shipping.",
    )),
    (("stream", "async", "poll", "run"), (
        "State transitions and partial-progress behavior can regress if the UI and backend contract are updated independently.",
    )),
    (("color", "theme", "ui", "mobile"), (
        "Visual fixes must be checked across responsive breakpoints and themes to avoid solving one mode while regressing another.",
    )),
)

CANNED_SENTENCES = (
    "Keep tracker, validation, and completion artifacts consistent with state.json.",
    "Read the source analysis and preserve its primary priorities before drafting implementation details.",
    "Create ordered phase folders and numbered specs that keep scope reviewable and idempotent.",
    "Refresh state and tracker output whenever specs, validations, or completion artifacts change.",
    "Confirm every generated spec keeps the fixed section structure intact.",
    "Confirm phase ordering matches the source analysis or the deterministic fallback derivation.",
    "Confirm tracker and state artifacts can be regenerated without duplicate entries.",
    "The feature folder contains the overview spec, state.json, tracker.md, and a validations directory.",
    "Every phase or fallback workstream is represented with deterministic numbering and slug naming.",
    "The generated artifacts are ready for tracking, validation, completion, and a completion note.",
    "Confirm every child spec in this phase maps back to a real bullet or requirement from the source section.",
    "Confirm cross-phase sequencing is explicit before implementation starts.",
    "Confirm security, testing, and conflict checks are addressed in the child specs.",
    "Phase scope and ordering are explicit enough for another engineer or agent to execute safely.",
    "Tracker updates can distinguish this phase from the rest of the feature without ambiguity.",
    "Record any implementation notes or target file decisions in tracker.md as the work evolves.",
    "Choose the narrowest viable change set that satisfies the requirement without adding debt or duplication.",
    "Update validation evidence and tests alongside the code change.",
    "The feature tracker must reflect the implementation result after the work lands.",
    "Confirm the implemented behavior is observable and testable.",
    "Confirm the change does not create security regressions, redundant layers, or unresolved conflicts.",
    "Confirm the affected files and notes are updated in tracker state after implementation.",
    "Verification steps exist for both the primary path and the main failure mode.",
    "The spec remains specific enough to execute without introducing follow-up debt.",
    "Keep the work bounded, testable, and compatible with adjacent feature work.",
    "Confirm the scope is still consistent with the source analysis after drafting.",
    "Confirm security, testing, and conflict mitigation requirements are explicit.",
    "The item can be implemented without additional planning decisions.",
    "The spec remains specific and free of placeholder debt.",
    "Current feature tracker and state index must be refreshed before implementation starts.",
    "Execution Mode: auto",
    "Depends On: none",
)

GENERATED_PREFIXES = (
    "Implement the outcome described by: ",
    "Create and maintain the feature folder `",
    "Capture the implementation sequence using the `",
    "Use the source section `",
    "Feature overview: `",
    "Phase overview: `",
    "Source section: `",
    "Source analysis: `",
    "All child specs under `",
)


def generated_exact_sentences() -> set[str]:
    sentences = set(DEFAULT_CONSTRAINTS)
    sentences.update(BASE_RISKS)
    sentences.update(FALLBACK_AREAS)
    sentences.update(CANNED_SENTENCES)
    for _words, phrases in AREA_RULES:
        sentences.update(phrases)
    for _words, phrases in RISK_RULES:
        sentences.update(phrases)
    return sentences


def normalize_evidence_text(text: str) -> str:
    cleaned = clean_inline_markdown(text)
    return re.sub(r"^\[(?: |x|X)\]\s*", "", cleaned).strip()


def is_placeholder(text: str) -> bool:
    lowered = normalize_evidence_text(text).lower().rstrip(".")
    return lowered in {"", "none recorded"}


def is_generated_evidence(text: str) -> bool:
    cleaned = normalize_evidence_text(text)
    if not cleaned or cleaned in generated_exact_sentences():
        return bool(cleaned)
    if cleaned.startswith("Translate `") and cleaned.endswith("into an executable, phase-aware implementation spec set."):
        return True
    if cleaned.startswith("Complete the ") and " workstream identified in `" in cleaned:
        return True
    if cleaned.startswith("The behavior described by `") and cleaned.endswith("` is implemented or fully specified."):
        return True
    return any(cleaned.startswith(prefix) for prefix in GENERATED_PREFIXES)


def evidence_fragments(text: str) -> list[str]:
    if not text or not text.strip():
        return []
    bullets = extract_bullets(text)
    if bullets:
        kept: list[str] = []
        for item in bullets:
            if is_placeholder(item) or is_generated_evidence(item):
                continue
            normalized = normalize_evidence_text(item)
            if normalized:
                kept.append(normalized)
        return kept
    if is_placeholder(text) or is_generated_evidence(text):
        return []
    cleaned = normalize_evidence_text(text)
    return [cleaned] if cleaned else []


def infer_dependencies(subject: str, analysis_rel: str, extra: list[str] | None = None) -> list[str]:
    dependencies = [
        f"Source analysis: `{analysis_rel}`",
        "Current feature tracker and state index must be refreshed before implementation starts.",
    ]
    if extra:
        dependencies.extend(extra)
    return dependencies


def _format_affected_areas(affected_areas: list[str]) -> list[str]:
    formatted: list[str] = []
    for item in affected_areas:
        if (
            "/" in item
            and not extract_file_paths(item)
            and _is_valid_file_candidate(item, explicit=True, allow_custom_ext=False)
        ):
            formatted.append(f"`{item}`")
        else:
            formatted.append(item)
    return formatted


def build_spec_context(
    *,
    title: str,
    objective: str,
    why: str,
    scope_items: list[str],
    approach_items: list[str],
    affected_areas: list[str],
    dependencies: list[str],
    risks: list[str],
    validation_items: list[str],
    acceptance_items: list[str],
    constraints: list[str] | None = None,
    execution_items: list[str] | None = None,
) -> dict[str, str]:
    return {
        "title": title,
        "objective": objective,
        "why": why,
        "scope": markdown_bullets(scope_items),
        "constraints": markdown_bullets(constraints or []),
        "implementation_approach": markdown_bullets(approach_items),
        "affected_areas": markdown_bullets(_format_affected_areas(affected_areas)),
        "dependencies": markdown_bullets(dependencies),
        "execution": markdown_bullets(execution_items or ["Execution Mode: auto", "Depends On: none"]),
        "risks_conflicts": markdown_bullets(risks),
        "validation_checklist": markdown_checklist(validation_items),
        "acceptance_criteria": markdown_checklist(acceptance_items),
    }


def build_light_spec_context(
    *,
    title: str,
    objective: str,
    scope_items: list[str],
    approach_items: list[str],
    affected_areas: list[str],
    risks: list[str],
    validation_items: list[str],
    acceptance_items: list[str],
    constraints: list[str] | None = None,
    execution_items: list[str] | None = None,
) -> dict[str, str]:
    return {
        "title": title,
        "objective": objective,
        "scope": markdown_bullets(scope_items),
        "constraints": markdown_bullets(constraints or []),
        "implementation_approach": markdown_bullets(approach_items),
        "affected_areas": markdown_bullets(_format_affected_areas(affected_areas)),
        "execution": markdown_bullets(execution_items or ["Execution Mode: sequential", "Depends On: none"]),
        "risks_conflicts": markdown_bullets(risks),
        "validation_checklist": markdown_checklist(validation_items),
        "acceptance_criteria": markdown_checklist(acceptance_items),
    }


def _extract_subsection_prose(text: str) -> str:
    paragraphs: list[str] = []
    current: list[str] = []
    in_bullet = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            if current:
                paragraphs.append(" ".join(current).strip())
                current = []
            in_bullet = False
            continue
        if re.match(r"^\s*(?:[-*]|\d+\.)\s+", raw_line):
            if current:
                paragraphs.append(" ".join(current).strip())
                current = []
            in_bullet = True
            continue
        if in_bullet and raw_line.startswith(("  ", "\t")):
            continue
        in_bullet = False
        if line.startswith("|"):
            continue
        current.append(clean_inline_markdown(line))
    if current:
        paragraphs.append(" ".join(current).strip())
    return " ".join(p for p in paragraphs if p)


def _extract_section_items(sections: list[dict[str, Any]], heading_keys: set[str]) -> list[str]:
    collected: list[str] = []
    for section in sections:
        if normalize_heading_key(section["title"]) not in heading_keys:
            continue
        bullets = extract_bullets(section["content"])
        if bullets:
            collected.extend(bullets)
        else:
            summary = summarize_text(section["content"], "")
            if summary:
                collected.append(summary)
    return dedupe_preserve_order(collected)


_PLAN_ITEM = re.compile(r"^(PR-\d+\.\d+)\s*:\s*(.+)", re.IGNORECASE | re.DOTALL)
_PLAN_FIELD_MULTILINE = re.compile(
    r"(?:^|\n)[ \t]*(?:[-*][ \t]+)?(?:\*\*|__|`|\*)?(closes|out of scope|scope|acceptance(?: criteria)?|depends on|model|effort|summary|execution mode)(?:[ \t]*:(?:\*\*|__|`|\*)?|(?:\*\*|__|`|\*)[ \t]*:)",
    re.IGNORECASE,
)

_PLAN_FIELD_INLINE = re.compile(
    r"(?:^|[:;|])[ \t]*(?:[-*][ \t]+)?(?:\*\*|__|`|\*)?(closes|out of scope|scope|acceptance(?: criteria)?|depends on|model|effort|summary|execution mode)(?:[ \t]*:(?:\*\*|__|`|\*)?|(?:\*\*|__|`|\*)[ \t]*:)",
    re.IGNORECASE,
)

_EMPTY_DECL_MULTILINE = re.compile(
    r"(?:^|\n)[ \t]*(?:[-*][ \t]+)?(?:\*\*|__|`|\*)?(?:depends on|execution mode)(?:\*\*|__|`|\*)?[ \t]*(?=\n|$)",
    re.IGNORECASE,
)

_EMPTY_DECL_INLINE = re.compile(
    r"(?:^|[:;|])[ \t]*(?:[-*][ \t]+)?(?:\*\*|__|`|\*)?(?:depends on|execution mode)(?:\*\*|__|`|\*)?[ \t]*(?=[;|]|$)",
    re.IGNORECASE,
)


def parse_plan_item(text: str) -> dict[str, Any]:
    """Read a named roadmap slice. Keep ordinary prose under the existing bullet rules."""
    match = _PLAN_ITEM.match(text)
    if not match:
        title, objective = split_bullet_title(text)
        return {"source_id": None, "title": title, "objective": objective, "fields": {}}
    source_id, body = match.groups()
    heading, newline, details = body.partition("\n")
    fields: dict[str, str] = {}
    # Standalone colon-less declarations must never fall back to default values.
    if _EMPTY_DECL_INLINE.search(heading) or _EMPTY_DECL_MULTILINE.search(details):
        raise SystemExit(f"{source_id}: missing Execution Mode or Depends On value.")
    matches = [*_PLAN_FIELD_INLINE.finditer(heading), *_PLAN_FIELD_MULTILINE.finditer(body, len(heading))]
    for i, marker in enumerate(matches):
        key = marker.group(1).lower().removesuffix(" criteria")
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        if marker.end() <= len(heading):
            end = min(end, len(heading))
        value = body[marker.end():end].strip(" \t\r\n|;,")
        if key == "depends on" and newline:
            dep_lines = [
                re.sub(r"^[ \t]*[-*][ \t]+", "", line).strip(" \t\r\n|;,")
                for line in value.splitlines()
                if line.strip()
            ]
            value = ", ".join(part for part in dep_lines if part)
        if not value or key in fields:
            label = {"depends on": "Depends On", "execution mode": "Execution Mode"}.get(key, key)
            raise SystemExit(f"{source_id}: empty or duplicate {label} field.")
        fields[key] = value
    for display_key in ("summary", "acceptance"):
        if display_key in fields:
            fields[display_key] = clean_inline_markdown(fields[display_key])
    description = body[:matches[0].start()] if matches else body
    raw_description = description.strip(": ;|")
    title = clean_inline_markdown(description.split(": ", 1)[0].strip(": ;|"))
    return {
        "source_id": source_id.upper(),
        "title": f"{source_id}: {title}",
        "objective": fields.get("summary") or clean_inline_markdown(raw_description),
        "scope": fields.get("scope") or raw_description,
        "fields": fields,
    }


def parse_analysis_blueprint(analysis_path: Path) -> dict[str, Any]:
    text = analysis_path.read_text(encoding="utf-8")
    sections = parse_markdown_sections(text)
    title = first_heading_title(text) or title_case_from_slug(slugify(analysis_path.stem))
    context_section = next((section for section in sections if normalize_heading_key(section["title"]) == "context"), None)
    feature_summary = summarize_text(context_section["content"], title) if context_section else title
    protected_paths = set(extract_file_paths("\n".join(_PROTECTED_PATH_DIRECTIVE_RE.findall(text))))
    writable_text = _PROTECTED_PATH_DIRECTIVE_RE.sub(" ", text)
    analysis_paths = [path for path in extract_file_paths(writable_text) if path not in protected_paths]

    constraint_headings = {"constraints", "non goals", "constraints and non goals", "guardrails"}
    risk_headings = {"risks", "risks conflicts", "risks and conflicts", "conflicts", "open questions", "edge cases"}
    validation_headings = {"validation", "validation checklist", "verification", "testing", "test plan"}
    acceptance_headings = {"acceptance", "acceptance criteria", "success criteria", "definition of done"}
    metadata_headings = (
        {"context", "priority recommendations"}
        | constraint_headings
        | risk_headings
        | validation_headings
        | acceptance_headings
    )

    base_metadata = {
        "title": title,
        "feature_summary": feature_summary,
        "analysis_paths": analysis_paths,
        "protected_paths": sorted(protected_paths),
        "constraints": _extract_section_items(sections, constraint_headings),
        "risks": _extract_section_items(sections, risk_headings),
        "validation_items": _extract_section_items(sections, validation_headings),
        "acceptance_items": _extract_section_items(sections, acceptance_headings),
    }

    explicit_phases: list[dict[str, Any]] = []
    for idx, section in enumerate(sections):
        match = re.match(r"^phase\s+(\d+)\s*[:\-–—]\s*(.+)$", section["title"], re.IGNORECASE)
        if match:
            phase_num = int(match.group(1))
            sub_chunks: list[str] = [section["content"]] if section["content"] else []
            sub_items: list[str] = list(extract_bullets(section["content"]))
            for sub in sections[idx + 1:]:
                if sub["level"] <= section["level"]:
                    break
                sub_title = clean_subject(sub["title"])
                sub_bullets = extract_bullets(sub["content"])
                if _PLAN_ITEM.match(sub_title):
                    # Preserve raw unfenced lines so backticks and line boundaries survive field splitting.
                    lines = [line.rstrip() for _, line in iter_unfenced_lines(sub["content"]) if line.strip()]
                    sub_items.append("\n".join([sub_title, *lines]))
                elif sub_bullets:
                    if sub_title:
                        sub_prose = _extract_subsection_prose(sub["content"])
                        parts = [sub_prose, *sub_bullets] if sub_prose else sub_bullets
                        sub_items.append(f"{sub_title}: {'; '.join(parts)}")
                    else:
                        sub_items.extend(sub_bullets)
                elif sub["content"]:
                    summary = summarize_text(sub["content"], sub_title)
                    sub_items.append(f"{sub_title}: {summary}" if sub_title else summary)
                elif sub_title:
                    sub_items.append(sub_title)
                if sub["content"]:
                    sub_chunks.append(f"### {sub['title']}\n{sub['content']}")
            merged_content = "\n\n".join(sub_chunks).strip()
            explicit_phases.append(
                {
                    "order": phase_num,
                    "phase_number": phase_num,
                    "subject": clean_subject(match.group(2)),
                    "source_heading": section["title"],
                    "content": merged_content,
                    "summary": summarize_text(section["content"] or merged_content, section["title"]),
                    "items": sub_items,
                }
            )
    if explicit_phases:
        return {
            **base_metadata,
            "derivation_method": "explicit-phase",
            "phases": sorted(explicit_phases, key=lambda item: item["order"]),
        }

    priority_phases: list[dict[str, Any]] = []
    for section in sections:
        match = re.match(r"^p(\d+)\s*[:\-–—]\s*(.+)$", section["title"], re.IGNORECASE)
        if match:
            priority_phases.append(
                {
                    "order": int(match.group(1)),
                    "subject": clean_subject(match.group(2)),
                    "source_heading": section["title"],
                    "content": section["content"],
                    "summary": summarize_text(section["content"], section["title"]),
                    "items": extract_bullets(section["content"]),
                }
            )
    if priority_phases:
        ordered = sorted(priority_phases, key=lambda item: item["order"])
        for index, phase in enumerate(ordered, start=1):
            phase["phase_number"] = index
        return {
            **base_metadata,
            "derivation_method": "priority",
            "phases": ordered,
        }

    theme_sections: list[dict[str, Any]] = []
    for section in sections:
        normalized = normalize_heading_key(section["title"])
        if section["level"] != 2:
            continue
        if normalized in metadata_headings:
            continue
        theme_sections.append(
            {
                "subject": clean_subject(section["title"]),
                "source_heading": section["title"],
                "content": section["content"],
                "summary": summarize_text(section["content"], section["title"]),
                "items": extract_bullets(section["content"]),
            }
        )
    if theme_sections:
        for index, phase in enumerate(theme_sections, start=1):
            phase["phase_number"] = index
        return {
            **base_metadata,
            "derivation_method": "theme",
            "phases": theme_sections,
        }

    root_items = extract_bullets(text)
    return {
        **base_metadata,
        "derivation_method": "root",
        "phases": [],
        "root_items": root_items,
    }


def parse_spec_sections(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    title = first_heading_title(text) or title_case_from_slug(slugify(path.stem))
    sections: dict[str, str] = {}
    for section in parse_markdown_sections(text):
        key = SECTION_KEY_MAP.get(normalize_heading_key(section["title"]))
        if key == "execution" and key in sections:
            raise SystemExit(f"{path}: duplicate Execution section.")
        if key:
            sections[key] = section["content"].strip()
    affected_content = sections.get("affected_areas", "")
    affected_areas = [clean_inline_markdown(item) for item in extract_bullets(affected_content)]
    if not affected_areas and affected_content:
        affected_areas = [clean_inline_markdown(affected_content)]
    affected_files = extract_affected_files(affected_content)
    try:
        execution_mode, depends_on = parse_execution_section(sections.get("execution", ""))
    except SystemExit as exc:
        raise SystemExit(f"{path}: Execution: {exc}") from exc
    return {
        "title": title,
        "sections": sections,
        "affected_areas": affected_areas,
        "affected_files": affected_files,
        "execution_mode": execution_mode,
        "depends_on": depends_on,
    }


def parse_validation_report(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    sections = {normalize_heading_key(section["title"]): section["content"].strip() for section in parse_markdown_sections(text)}
    metadata = sections.get("metadata", "")
    summary = sections.get("summary", "").strip() or None
    recommendations = extract_bullets(sections.get("recommendations", ""))
    target_id_match = re.search(r"-\s+Target ID:\s+`(.+?)`", metadata)
    target_kind_match = re.search(r"-\s+Target Kind:\s+`(.+?)`", metadata)
    date_match = re.search(r"-\s+Date:\s+([0-9]{4}-[0-9]{2}-[0-9]{2})", metadata)
    scores: dict[str, int] = {}
    for line in sections.get("scores", "").splitlines():
        row_match = re.match(r"^\|\s*(.+?)\s*\|\s*(\d+)\s*\|\s*(.+?)\s*\|$", line.strip())
        if not row_match:
            continue
        category = slugify(row_match.group(1), max_length=80).replace("-", "_")
        if category == "category":
            continue
        scores[category] = int(row_match.group(2))
    return {
        "target_id": target_id_match.group(1) if target_id_match else None,
        "target_kind": target_kind_match.group(1) if target_kind_match else None,
        "date": date_match.group(1) if date_match else None,
        "summary": summary,
        "scores": scores,
        "recommendations": recommendations,
    }


def detect_implementation_category(target_text: str, file_paths: list[str], affected_areas: list[str], explicit_override: str | None = None) -> tuple[str, list[tuple[str, int]]]:
    if explicit_override:
        category = explicit_override.upper()
        if category not in IMPLEMENT_CATEGORY_VALUES:
            raise SystemExit(
                f"Invalid category '{explicit_override}'. Expected one of: {', '.join(IMPLEMENT_CATEGORY_VALUES)}"
            )
        return category, [(category, 100)]

    scores = {category: 0 for category in IMPLEMENT_CATEGORY_VALUES}
    combined = f"{target_text}\n" + "\n".join(file_paths + affected_areas)
    lowered = combined.lower()

    for path in file_paths:
        normalized = path.lower()
        is_src_backend_ext = normalized.startswith("src/") and normalized.endswith(BACKEND_SRC_SUFFIXES)
        if (normalized.startswith("src/") and not is_src_backend_ext) or "/components/" in normalized or "/hooks/" in normalized:
            scores["FRONTEND"] += 6
        if (
            normalized.startswith("server/")
            or "/api/" in normalized
            or "bff" in normalized
            or (normalized.startswith("src/") and normalized.endswith(BACKEND_LANG_SRC_SUFFIXES))
        ):
            scores["BACKEND"] += 7
        if normalized.startswith("tests/") or normalized.endswith(".spec.ts") or normalized.endswith(".test.ts") or "playwright" in normalized:
            scores["QA"] += 8
        if normalized.startswith("scripts/") or normalized.endswith(".sh") or (
            normalized.endswith(".py") and not normalized.startswith(("src/", "server/", "tests/"))
        ):
            scores["SCRIPTS"] += 8
        if ".github/workflows/" in normalized or "buildkite" in normalized or "jenkins" in normalized:
            scores["CICD"] += 10
        if any(token in normalized for token in ("k8s", "kubernetes", "helm", "ingress", "deployment", "daemonset", "statefulset")):
            scores["K8S"] += 12
        if any(token in normalized for token in ("dockerfile", "docker-compose", "terraform", "ansible", "nginx", "grafana", "prometheus")):
            scores["DEVOPS"] += 9

    keyword_map = {
        "FRONTEND": ("frontend", "ui", "ux", "layout", "responsive", "theme", "color", "contrast", "component", "sidebar", "modal", "viewer"),
        "BACKEND": ("backend", "server", "bff", "session", "auth", "csrf", "rate limit", "request body", "proxy", "endpoint", "streaming", "gateway"),
        "DEVOPS": ("deploy", "ops", "infra", "observability", "logging", "healthcheck", "readiness", "graceful shutdown", "cache headers"),
        "K8S": ("k8s", "kubernetes", "helm", "configmap", "secret", "cronjob", "serviceaccount", "ingress"),
        "SCRIPTS": ("script", "scripts", "automation", "cli", "command", "generator", "sync-state"),
        "CICD": ("ci", "cd", "pipeline", "workflow", "release", "build", "merge gate"),
        "QA": ("qa", "test", "tests", "playwright", "vitest", "jest", "verification", "accessibility", "wcag"),
    }
    for category, keywords in keyword_map.items():
        for keyword in keywords:
            if keyword in lowered:
                scores[category] += 3

    ordered = sorted(
        ((category, score) for category, score in scores.items() if score > 0 and category != "GENERAL"),
        key=lambda item: (-item[1], IMPLEMENT_CATEGORY_VALUES.index(item[0])),
    )
    if not ordered:
        return "GENERAL", [("GENERAL", 1)]
    return ordered[0][0], ordered


def parse_completion_document(text: str) -> dict[str, str]:
    found = {normalize_heading_key(section["title"]): section["content"].strip() for section in parse_markdown_sections(text)}
    parsed: dict[str, str] = {}
    for heading, key in COMPLETION_SECTIONS:
        parsed[key] = found.get(normalize_heading_key(heading), "- No entry recorded.")
    return parsed


def _is_glob_pattern(path: str) -> bool:
    return any(ch in path for ch in ("*", "?", "["))


def _normalize_scope_path(path: str) -> tuple[str, bool]:
    cleaned = path.strip().replace("\\", "/")
    if not cleaned or cleaned.startswith("/"):
        return "", False
    raw_parts = [p for p in cleaned.split("/") if p and p != "."]
    saw_glob = False
    glob_traversal = False
    prefix_before_glob: list[str] = []
    for part in raw_parts:
        if _is_glob_pattern(part):
            saw_glob = True
        elif part == ".." and saw_glob:
            glob_traversal = True
            break
        elif not saw_glob:
            prefix_before_glob.append(part)
    if glob_traversal:
        if not prefix_before_glob:
            return ".", True
        norm_prefix = posixpath.normpath("/".join(prefix_before_glob))
        if norm_prefix == ".." or norm_prefix.startswith("../"):
            return "", False
        if norm_prefix in ("", "."):
            return ".", True
        return f"{norm_prefix}/**", True
    had_trailing_slash = (
        cleaned.endswith("/")
        or cleaned.endswith("/.")
        or cleaned.endswith("/..")
        or cleaned in (".", "..")
    )
    norm = posixpath.normpath(cleaned)
    if norm == ".." or norm.startswith("../"):
        return "", False
    if norm == ".":
        return ".", True
    return norm, had_trailing_slash


def _is_directory_scope(norm_path: str, had_trailing_slash: bool) -> bool:
    if had_trailing_slash:
        return True
    if norm_path in REPO_PATH_PREFIXES:
        return True
    basename = norm_path.rsplit("/", 1)[-1]
    return "." not in basename.lstrip(".") and basename not in KNOWN_EXACT_FILENAMES


def _glob_fixed_prefix(pattern: str) -> str:
    parts: list[str] = []
    for segment in pattern.split("/"):
        if _is_glob_pattern(segment):
            break
        parts.append(segment)
    return "/".join(parts)


def _glob_segment_to_regex(segment: str) -> str:
    out: list[str] = []
    i = 0
    n = len(segment)
    while i < n:
        ch = segment[i]
        if ch == "*":
            out.append("[^/]*")
            i += 1
        elif ch == "?":
            out.append("[^/]")
            i += 1
        elif ch == "[":
            j = i + 1
            if j < n and segment[j] in ("!", "^"):
                j += 1
            if j < n and segment[j] == "]":
                j += 1
            while j < n and segment[j] != "]":
                j += 1
            if j >= n:
                out.append(re.escape(ch))
                i += 1
            else:
                stuff = segment[i + 1 : j].replace("\\", "\\\\")
                if stuff.startswith("!"):
                    stuff = "^" + stuff[1:]
                out.append(f"[{stuff}]")
                i = j + 1
        else:
            out.append(re.escape(ch))
            i += 1
    return "".join(out)


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    raw_segments = [seg for seg in pattern.split("/") if seg]
    if not raw_segments:
        return re.compile("^$")
    segments: list[str] = []
    for seg in raw_segments:
        if seg == "**" and segments and segments[-1] == "**":
            continue
        segments.append(seg)
    parts: list[str] = []
    for idx, seg in enumerate(segments):
        is_last = idx == len(segments) - 1
        if seg == "**":
            if is_last:
                parts.append("(?:/.*)?" if parts else ".*")
            else:
                parts.append("/(?:.*/)?" if parts else "(?:.*/)?")
        else:
            seg_rx = _glob_segment_to_regex(seg)
            if parts and not parts[-1].endswith("/)?") and not parts[-1].endswith("/"):
                parts.append("/")
            parts.append(seg_rx)
    return re.compile("^" + "".join(parts) + "$")


def _paths_overlap(a: str, b: str) -> bool:
    norm_a, slash_a = _normalize_scope_path(a)
    norm_b, slash_b = _normalize_scope_path(b)
    if not norm_a or not norm_b:
        return False
    if norm_a == "." or norm_b == ".":
        return True
    if norm_a == norm_b:
        return True
    if norm_b.startswith(norm_a + "/") or norm_a.startswith(norm_b + "/"):
        return True
    a_glob = _is_glob_pattern(norm_a)
    b_glob = _is_glob_pattern(norm_b)
    if a_glob and not b_glob:
        if _glob_to_regex(norm_a).match(norm_b):
            return True
        if _is_directory_scope(norm_b, slash_b):
            pref_a = _glob_fixed_prefix(norm_a)
            if not pref_a or norm_b == pref_a or norm_b.startswith(pref_a + "/") or pref_a.startswith(norm_b + "/"):
                return True
    if b_glob and not a_glob:
        if _glob_to_regex(norm_b).match(norm_a):
            return True
        if _is_directory_scope(norm_a, slash_a):
            pref_b = _glob_fixed_prefix(norm_b)
            if not pref_b or norm_a == pref_b or norm_a.startswith(pref_b + "/") or pref_b.startswith(norm_a + "/"):
                return True
    if a_glob and b_glob:
        pref_a = _glob_fixed_prefix(norm_a)
        pref_b = _glob_fixed_prefix(norm_b)
        if not pref_a or not pref_b:
            return True
        if pref_a == pref_b or pref_b.startswith(pref_a + "/") or pref_a.startswith(pref_b + "/"):
            return True
    return False


def _expand_scope_files(scope: list[str], graph: dict[str, Any]) -> list[str]:
    indexed_files: set[str] = graph.get("indexed_files", set())
    expanded: list[str] = []
    for entry in scope:
        norm, had_slash = _normalize_scope_path(entry)
        if not norm:
            continue
        if _is_glob_pattern(norm) or _is_directory_scope(norm, had_slash):
            matched = sorted(fp for fp in indexed_files if _paths_overlap(entry, fp))
            if matched:
                expanded.extend(matched)
            else:
                expanded.append(norm)
        else:
            expanded.append(norm)
    return dedupe_preserve_order(expanded)


def scopes_overlap(scope_a: list[str], scope_b: list[str]) -> bool:
    for path_a in scope_a:
        for path_b in scope_b:
            if _paths_overlap(path_a, path_b):
                return True
    return False
