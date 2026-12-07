#!/usr/bin/env python3
"""pre-push dry-run check against the review ledger.

Git calls a pre-push hook with the remote name and URL, and one line per ref
on stdin: `<local ref> <local sha> <remote ref> <remote sha>`. This hook
records whether the pushed head has a PASS verdict in the ledger. It is
dry-run only: it warns and returns 0, so it cannot block a push.
"""
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone

MARKER = "arduscope-review-hook"
SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")


def git(args):
    result = subprocess.run(["git", *args], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE)
    if result.returncode != 0:
        return None
    return result.stdout.decode().strip()


def git_common_dir():
    path = git(["rev-parse", "--git-common-dir"])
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
    if not os.path.exists(path):
        return []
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
        return entries
    return entries


def find_pass(entries, sha):
    return any(isinstance(entry, dict) and entry.get("head_sha") == sha
               and entry.get("verdict") == "PASS" for entry in entries)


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
        return 0
    ledger = os.path.join(common, "review-ledger.jsonl")
    record_path = os.path.join(common, "review-hook-dryrun.jsonl")
    entries = ledger_entries(ledger)
    for ref in read_refs(sys.stdin):
        passed = find_pass(entries, ref["local_sha"])
        append_record(record_path, {
            "mode": "dry-run",
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "remote": remote,
            **ref,
            "result": "pass" if passed else "no_pass",
        })
        verdict = "PASS" if passed else "no PASS"
        print(f"{MARKER}: {verdict} ledger entry for {ref['local_sha'][:12]} "
              f"({ref['remote_ref']}); dry-run, push continues", file=sys.stderr)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except Exception as exc:  # dry-run: a hook failure must not block a push
        print(f"{MARKER}: dry-run check failed: {exc}; push continues", file=sys.stderr)
        sys.exit(0)
