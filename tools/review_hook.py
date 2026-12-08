#!/usr/bin/env python3
"""pre-push check against the review ledger.

Git calls a pre-push hook with the remote name and URL, and one line per ref
on stdin: `<local ref> <local sha> <remote ref> <remote sha>`. This hook
records whether the pushed head has a complete PASS in the ledger.

The mode comes from `<git-common-dir>/review-hook-mode`: `dry-run` (the
default when the file is absent) warns and returns 0; `block` refuses a push
without a complete PASS. A `chore: release vX.Y.Z` commit is exempt when its
parent holds the complete PASS, because release.py creates that commit after
the reviewed head.
"""
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone

import version_source

MARKER = "arduscope-review-hook"
MODE_FILE = "review-hook-mode"
MODES = ("dry-run", "block")
RELEASE_SUBJECT = re.compile(r"^chore: release v([0-9]+\.[0-9]+\.[0-9]+)$")
RELEASE_FILES = {"CHANGELOG.md", "src/arduscope/__init__.py"}
VERSION_FILE = "src/arduscope/__init__.py"
SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")


def git_or_none(args, binary=False):
    result = subprocess.run(["git", *args], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE)
    if result.returncode != 0:
        return None
    return result.stdout if binary else result.stdout.decode().strip()


def git_common_dir():
    path = git_or_none(["rev-parse", "--git-common-dir"])
    if not path:
        return None
    if not os.path.isabs(path):
        path = os.path.join(os.getcwd(), path)
    return os.path.abspath(path)


def read_refs(stream):
    refs = []
    for line in stream:
        parts = line.split()
        if len(parts) != 4:
            continue
        local_ref, local_sha, remote_ref, remote_sha = parts
        if local_ref == "(delete)":
            continue
        if not local_ref.startswith("refs/"):
            continue
        if not remote_ref.startswith("refs/"):
            continue
        if not SHA.fullmatch(local_sha) or not SHA.fullmatch(remote_sha):
            continue
        if len(local_sha) != len(remote_sha):
            continue
        if set(local_sha) <= {"0"}:
            continue
        refs.append({"local_ref": local_ref, "local_sha": local_sha,
                     "remote_ref": remote_ref, "remote_sha": remote_sha})
    return refs


def ledger_entries(path):
    """The entries read, and whether the whole ledger was read."""
    if not os.path.exists(path):
        return [], True
    entries = []
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    value = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(value, dict):
                    entries.append(value)
    except OSError:
        return entries, False
    return entries, True


def read_mode(common):
    path = os.path.join(common, MODE_FILE)
    if not os.path.exists(path):
        return "dry-run"
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            mode = fh.read().strip()
    except OSError:
        return "block"
    return mode if mode in MODES else "block"


def complete_pass(entries, sha):
    """Whether every reviewer's latest ArduScope code verdict for sha is PASS."""
    latest = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if (entry.get("project") != "arduscope"
                or entry.get("review_kind") != "code"
                or entry.get("head_sha") != sha):
            continue
        model = entry.get("model")
        if not isinstance(model, str) or not model.strip():
            continue
        latest[model.strip()] = entry.get("verdict")
    return bool(latest) and all(verdict == "PASS" for verdict in latest.values())


def _version_at(rev):
    data = git_or_none(["show", f"{rev}:{VERSION_FILE}"], binary=True)
    if data is None:
        return None, None
    try:
        version = version_source.source_version(
            data, f"{rev}:{VERSION_FILE}")
    except version_source.VersionSourceError:
        return None, None
    return version, data


def release_parent(sha):
    """The parent of a release.py commit, or None when sha is not one.

    The subject alone is not enough: the commit must touch exactly the two
    files release.py writes, and its version file may differ from the
    parent's only in the version literal, which must match the subject.
    """
    subject = git_or_none(["log", "-1", "--format=%s", sha])
    if not subject:
        return None
    match = RELEASE_SUBJECT.match(subject.strip())
    if not match:
        return None
    version = match.group(1)
    line = git_or_none(["rev-list", "--parents", "-n", "1", sha])
    if not line:
        return None
    parts = line.split()
    if len(parts) < 2:
        return None
    parent = parts[1]
    files = git_or_none(["diff", "--name-only", "--no-renames", parent, sha])
    if not files or set(files.splitlines()) != RELEASE_FILES:
        return None
    new_version, new_bytes = _version_at(sha)
    old_version, old_bytes = _version_at(parent)
    if new_version != version or old_version is None or new_version == old_version:
        return None
    try:
        if version_source.replaced(old_bytes, new_version) != new_bytes:
            return None
    except version_source.VersionSourceError:
        return None
    return parent


def check_ref(entries, sha):
    if complete_pass(entries, sha):
        return "pass", {}
    parent = release_parent(sha)
    if parent and complete_pass(entries, parent):
        return "pass_release_exemption", {"parent": parent}
    return "no_pass", {}


def append_record(path, record):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    line = (json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n").encode()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        os.write(fd, line)
        os.fsync(fd)
    finally:
        os.close(fd)


def main(argv):
    remote = argv[1] if len(argv) > 1 else "?"
    common = git_common_dir()
    if common is None:
        return 1
    mode = read_mode(common)
    ledger = os.path.join(common, "review-ledger.jsonl")
    record_path = os.path.join(common, "review-hook-dryrun.jsonl")
    entries, ledger_ok = ledger_entries(ledger)
    denied = False
    for ref in read_refs(sys.stdin):
        if ledger_ok:
            result, detail = check_ref(entries, ref["local_sha"])
        else:
            result, detail = "ledger_error", {}
        append_record(record_path, {
            "mode": mode,
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "remote": remote,
            **ref,
            **detail,
            "ledger_ok": ledger_ok,
            "result": result,
        })
        if result == "no_pass":
            denied = mode == "block"
            tail = "push blocked" if denied else "dry-run, push continues"
            print(f"{MARKER}: no complete PASS for {ref['local_sha'][:12]} "
                  f"({ref['remote_ref']}); {tail}", file=sys.stderr)
        elif result == "ledger_error":
            denied = mode == "block"
            tail = "push blocked" if denied else "dry-run, push continues"
            print(f"{MARKER}: ledger unreadable for {ref['local_sha'][:12]} "
                  f"({ref['remote_ref']}); {tail}", file=sys.stderr)
        else:
            note = (f" (release commit, parent {detail['parent'][:12]})"
                    if result == "pass_release_exemption" else "")
            print(f"{MARKER}: PASS for {ref['local_sha'][:12]} "
                  f"({ref['remote_ref']}){note}; mode {mode}", file=sys.stderr)
    return 1 if denied else 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except Exception as exc:
        common = git_common_dir()
        mode = read_mode(common) if common else "block"
        tail = "push blocked" if mode == "block" else "dry-run, push continues"
        print(f"{MARKER}: check failed: {exc}; {tail}", file=sys.stderr)
        sys.exit(1 if mode == "block" else 0)
