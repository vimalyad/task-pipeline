"""Splitting an upstream PR diff into the gold patch (production code) and the test patch (graded test files)."""
from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath

TEST_DIR_NAMES = {"test", "tests", "__tests__", "spec", "specs", "testing", "testdata", "test-data", "test_data",
                  "__snapshots__", "__fixtures__", "fixtures", "e2e", "unit", "integration", "snapshots"}
TEST_FILE_RES = [re.compile(p) for p in (
    r"(^|/)test_[^/]*\.py$", r"(^|/)[^/]*_test\.py$", r"(^|/)conftest\.py$",
    r"\.(test|spec)\.[cm]?[jt]sx?$", r"\.(test|spec)\.(vue|svelte)$", r"(^|/)[^/]*_test\.go$",
    r"(^|/)[^/]*Tests?\.(java|kt|cs|swift)$", r"(^|/)[^/]*_spec\.rb$", r"(^|/)test_[^/]*\.rb$", r"\.snap$",
)]
# changelog and release-note files: neither the fix nor a test; left out of both patches
DOC_RES = [re.compile(p, re.I) for p in (
    r"(^|/)(CHANGES|CHANGELOG|HISTORY|NEWS|RELEASE[-_]?NOTES)(\.[a-z]+)?$", r"(^|/)\.changeset/", r"(^|/)changelog\.d/",
    r"(^|/)newsfragments/", r"(^|/)changes/[^/]+\.(md|rst|txt)$",
)]
LANGUAGE_BY_EXT = {".py": "python", ".ts": "typescript", ".tsx": "typescript", ".mts": "typescript", ".cts": "typescript",
                   ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".vue": "javascript",
                   ".svelte": "javascript", ".rs": "rust", ".go": "go", ".c": "c", ".h": "c", ".cc": "cpp", ".cpp": "cpp",
                   ".hpp": "cpp", ".cs": "csharp", ".java": "java", ".kt": "kotlin", ".rb": "ruby", ".php": "php",
                   ".swift": "swift", ".scss": "css", ".css": "css", ".less": "css"}


def is_test_path(path: str) -> bool:
    p = PurePosixPath(path)
    if any(r.search(path) for r in TEST_FILE_RES):
        return True
    return any(part.lower() in TEST_DIR_NAMES for part in p.parts[:-1])


def is_doc_path(path: str) -> bool:
    return any(r.search(path) for r in DOC_RES)


@dataclass
class FilePatch:
    path: str
    text: str
    old_path: str = ""

    @property
    def binary(self) -> bool:
        return "\nGIT binary patch\n" in self.text or "\nBinary files " in self.text


@dataclass
class Split:
    gold: list[FilePatch] = field(default_factory=list)
    tests: list[FilePatch] = field(default_factory=list)
    dropped: list[FilePatch] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def gold_diff(self) -> str:
        return "".join(f.text for f in self.gold)

    @property
    def test_diff(self) -> str:
        return "".join(f.text for f in self.tests)


_HEADER = re.compile(r"^diff --git a/(.*?) b/(.*?)$", re.M)


def parse_diff(diff: str) -> list[FilePatch]:
    """Cuts a `git diff` into one block per file, keeping every byte of each block."""
    starts = [m.start() for m in _HEADER.finditer(diff)]
    out = []
    for i, s in enumerate(starts):
        block = diff[s: starts[i + 1] if i + 1 < len(starts) else len(diff)]
        m = _HEADER.match(block)
        old, new = m.group(1), m.group(2)
        if not block.endswith("\n"):
            block += "\n"
        out.append(FilePatch(path=new, text=block, old_path=old))
    return out


_INLINE_RUST_TESTS = re.compile(r"^\+.*#\[cfg\(test\)\]", re.M)


def split_pr_diff(diff: str) -> Split:
    """Tests go to the test patch, changelog entries are dropped, the rest is the gold patch. Notes flag what a
    person should look at: inline Rust tests in a source file, binary hunks, a PR with no test change."""
    sp = Split()
    for fp in parse_diff(diff):
        if is_doc_path(fp.path):
            sp.dropped.append(fp)
        elif is_test_path(fp.path) or (fp.old_path != fp.path and is_test_path(fp.old_path)):
            sp.tests.append(fp)
        else:
            sp.gold.append(fp)
            if fp.path.endswith(".rs") and _INLINE_RUST_TESTS.search(fp.text):
                sp.notes.append(f"{fp.path}: adds #[cfg(test)] code inside a source file; move those tests out first")
        if fp.binary:
            sp.notes.append(f"{fp.path}: binary change")
    if not sp.tests:
        sp.notes.append("the PR changes no test file: tests must be written for this task")
    if not sp.gold:
        sp.notes.append("the PR changes no production file")
    return sp


def protected_globs(test_paths: list[str]) -> list[str]:
    """protected_paths for config.json: each graded file exactly. They must cover every test_patch path and match
    no gold path; exact paths do both."""
    return sorted(set(test_paths))


def covers(patterns: list[str], path: str) -> bool:
    return any(fnmatch.fnmatchcase(path, p) for p in patterns)


def guess_language(paths: list[str]) -> str:
    counts: dict[str, int] = {}
    for p in paths:
        lang = LANGUAGE_BY_EXT.get(PurePosixPath(p).suffix.lower())
        if lang and lang != "css":
            counts[lang] = counts.get(lang, 0) + 1
    return max(counts, key=counts.get) if counts else ""
