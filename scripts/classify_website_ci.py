"""Classify a NUL-delimited Git path list for this repository's PR workflow."""

import os
import re
import subprocess
import sys

import yaml

_SITE_FILES = {
    "website/404.html",
    "website/README.md",
    "website/agent-tools.js",
    "website/agents/benchmarks.json",
    "website/agents/benchmarks.schema.json",
    "website/agents/index.html",
    "website/benchmarks.md",
    "website/benchmarks/index.html",
    "website/data/benchmarks-support-triage.json",
    "website/data/download-stats.json",
    "website/data/practice-stats.json",
    "website/index.html",
    "website/llms.txt",
    "website/robots.txt",
    "website/script.js",
    "website/sitemap.xml",
    "website/styles.css",
}
_SITE_TOOLS = {
    "scripts/import_benchmark_run.py",
    "scripts/render_agent_surfaces.py",
    "scripts/render_benchmarks_page.py",
    "scripts/update_practice_stats.py",
}
_SITE_TESTS = {
    "tests/test_agent_surfaces_about.py",
    "tests/test_benchmark_completed_table.py",
    "tests/test_import_benchmark_run.py",
    "tests/test_import_local_benchmark_run.py",
    "tests/test_practice_stats_update.py",
}
_SITE_TEST = re.compile(r"tests/test_(?:website|benchmarks)_[a-z0-9_]+\.py")
_IMAGE = re.compile(r"website/assets/[a-zA-Z0-9_-]+\.(?:png|jpg|jpeg|webp|avif|ico)")
_MANIFEST = re.compile(r"manifests/(website-[a-z0-9-]+)\.manifest\.yaml")
_LOCK = re.compile(r"\.maid/plan-locks/(website-[a-z0-9-]+)\.lock\.json")


def _site_file(path: str) -> bool:
    return (
        path in _SITE_FILES
        or path in _SITE_TOOLS
        or path in _SITE_TESTS
        or bool(_SITE_TEST.fullmatch(path) or _IMAGE.fullmatch(path))
    )


def _owns_site_change(content: bytes, changed: set[str]) -> bool:
    manifest = yaml.safe_load(content)
    if not isinstance(manifest, dict) or manifest.get("supersedes"):
        return False
    files = manifest.get("files")
    if not isinstance(files, dict):
        return False
    writes = set()
    for role in ("create", "edit", "scope", "delete"):
        entries = files.get(role, [])
        if not isinstance(entries, list):
            return False
        for entry in entries:
            path = entry.get("path") if isinstance(entry, dict) else entry
            if not isinstance(path, str) or not _site_file(path):
                return False
            writes.add(path)
    return bool(writes & changed)


def _website_contracts(paths: list[str], revisions: list[str]) -> set[str]:
    changed = set(paths)
    qualified = set()
    for path in changed:
        match = _MANIFEST.fullmatch(path)
        if not match:
            continue
        versions = []
        for revision in revisions:
            entry = subprocess.check_output(["git", "ls-tree", revision, "--", path])
            if entry:
                if not entry.startswith(b"100644 blob "):
                    break
                content = subprocess.check_output(["git", "show", f"{revision}:{path}"])
                versions.append(_owns_site_change(content, changed))
        else:
            if versions and all(versions):
                qualified.add(match[1])
    return qualified


def classify_website_paths(paths: list[str], website_contracts: set[str]) -> str:
    """Select a lane using the paths and the independently verified site contracts."""
    changed = set(paths)
    site_changes = {path for path in changed if _site_file(path)}
    if not site_changes:
        return "full"
    for path in changed - site_changes:
        manifest = _MANIFEST.fullmatch(path)
        if manifest and manifest[1] in website_contracts:
            continue
        lock = _LOCK.fullmatch(path)
        if (
            lock
            and lock[1] in website_contracts
            and f"manifests/{lock[1]}.manifest.yaml" in changed
        ):
            continue
        return "full"
    return "website-python" if changed & _SITE_TOOLS else "website"


def _main() -> None:
    data = sys.stdin.buffer.read()
    paths = os.fsdecode(data[:-1]).split("\0") if data.endswith(b"\0") else []
    base, head = sys.argv[1:]
    print(classify_website_paths(paths, _website_contracts(paths, [base, head])))


if __name__ == "__main__":
    _main()
