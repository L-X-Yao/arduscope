#!/usr/bin/env python3
"""Review packet tool for ArduScope (spec: review-packet-spec.md v0.2).

Commands:
  emit    build a frozen review packet from a git checkout
  verify  check a verdict JSON against its packet (hashes, schema, evidence)
  ledger  append a verdict to the ledger / query it

The cross-project spec lives at ~/.local/share/ai-eval/review-packet-spec.md.
Stdlib only. Canonical JSON for hashing: sorted keys, no spaces, UTF-8.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone

TOOL_VERSION = "review-packet-arduscope/1"
PROJECTS = ("argus", "arduscope", "msc", "astrax")
DEFAULT_SENSITIVE = r"(?i)(auth|token|secret|credential|\.env|deploy|release|local_paths)"

SECRET_PATTERNS = [
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("aws-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("bearer", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{20,}")),
    ("assignment", re.compile(
        r"(?i)\b(api[_-]?key|secret|token|password|passwd)\b\s*[:=]\s*['\"]?[A-Za-z0-9+/=_-]{16,}")),
    ("hex-48", re.compile(r"\b[0-9a-fA-F]{48}\b")),
]


def find_secrets(text):
    return [name for name, pattern in SECRET_PATTERNS if pattern.search(text)]


def die(msg, code=2):
    sys.stderr.write(f"FAIL review packet: {msg}\n")
    raise SystemExit(code)


def git(repo, args, binary=False, raw=False):
    result = subprocess.run(["git", *args], cwd=repo, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE)
    if result.returncode != 0:
        die(f"git {' '.join(args)}: {result.stderr.decode(errors='replace').strip()}")
    if binary:
        return result.stdout
    text = result.stdout.decode()
    return text if raw else text.strip()


def git_common_dir(repo):
    path = git(repo, ["rev-parse", "--git-common-dir"])
    if not os.path.isabs(path):
        path = os.path.join(repo, path)
    return os.path.abspath(path)


def default_ledger(repo):
    return os.path.join(git_common_dir(repo), "review-ledger.jsonl")


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def load_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        die(f"cannot read {path}: {exc}")


def scan_file(path, hits):
    with open(path, encoding="utf-8", errors="replace") as fh:
        hits.extend(find_secrets(fh.read()))


def status_paths(raw):
    """Paths from `git status --porcelain=v1 -z`, rename new side only."""
    entries = [entry for entry in raw.split("\0") if entry]
    paths = []
    index = 0
    while index < len(entries):
        entry = entries[index]
        paths.append(entry[3:])
        # A rename or copy entry is followed by the old path as its own entry.
        if "R" in entry[:2] or "C" in entry[:2]:
            index += 2
        else:
            index += 1
    return paths


def cmd_emit(args):
    repo = os.path.abspath(args.repo)
    if not os.path.isdir(repo):
        die(f"not a directory: {repo}")
    git(repo, ["rev-parse", "--git-dir"])

    head_ref = args.head or "HEAD"
    head_sha = git(repo, ["rev-parse", "--verify", f"{head_ref}^{{commit}}"])
    head_tree = git(repo, ["rev-parse", f"{head_ref}^{{tree}}"])
    branch = git(repo, ["rev-parse", "--abbrev-ref", "HEAD"])
    untracked_hits = []
    # --untracked-files=all overrides status.showUntrackedFiles, so a
    # repository setting cannot hide an untracked file from the freeze.
    status = git(repo, ["status", "--porcelain=v1", "-z", "--untracked-files=all"],
                 raw=True)

    if args.base:
        base = git(repo, ["rev-parse", "--verify", f"{args.base}^{{commit}}"])
        merge_base = git(repo, ["merge-base", base, head_sha])
        base_tree = git(repo, ["rev-parse", f"{merge_base}^{{tree}}"])
        diff = git(repo, ["diff", "--binary", "--full-index", merge_base, head_sha],
                   binary=True)
        names = git(repo, ["diff", "--name-only", "-z", merge_base, head_sha], raw=True)
        files = [f for f in names.split("\0") if f]
        # Refs pin the content, but a dirty checkout means the writer may
        # believe uncommitted work is included: treat as provisional.
        worktree = "clean" if not status else "provisional"
        worktree_hash = "refs-frozen"
    else:
        merge_base = None
        base_tree = None
        diff = git(repo, ["diff", "--binary", "--full-index", "HEAD"], binary=True)
        files = status_paths(status)
        worktree = "clean" if not status else "provisional"
        digest = hashlib.sha256(diff)
        untracked_hits = []
        untracked = git(repo, ["ls-files", "--others", "--exclude-standard", "-z"], raw=True)
        for rel in [f for f in untracked.split("\0") if f]:
            full = os.path.join(repo, rel)
            try:
                st = os.lstat(full)
            except OSError as exc:
                die(f"untracked vanished: {rel}: {exc}")
            digest.update(f"{rel}\0{st.st_mode}\0".encode())
            if os.path.islink(full):
                target = os.readlink(full)
                digest.update(b"symlink\0")
                digest.update(target.encode())
                untracked_hits.extend(find_secrets(target))
            elif os.path.isfile(full):
                with open(full, "rb") as fh:
                    content = fh.read()
                digest.update(content)
                untracked_hits.extend(find_secrets(content.decode("utf-8", "replace")))
        worktree_hash = digest.hexdigest()[:16] if status else "clean"

    sensitive_re = re.compile(args.sensitive_regex or DEFAULT_SENSITIVE)
    sensitive = [f for f in files if sensitive_re.search(f)]

    brief = None
    if args.brief:
        with open(args.brief, "rb") as fh:
            brief = {"path": args.brief, "sha256": sha256(fh.read())}

    secret_hits = find_secrets(diff.decode("utf-8", "replace")) + untracked_hits
    for material in (args.test, args.gate, args.evidence):
        if material:
            scan_file(material, secret_hits)
    if secret_hits:
        die("possible secrets in packet material: " + ", ".join(sorted(set(secret_hits))))

    test = load_json(args.test) if args.test else {
        "command": None, "exit_code": None, "passed": None, "failed": None,
        "skipped": None, "ran_by": None, "evidence_level": "NO_DATA",
        "log_sha256": None,
    }
    env_lock = load_json(args.env) if args.env else None
    gate = load_json(args.gate) if args.gate else None
    evidence = load_json(args.evidence) if args.evidence else None

    packet = {
        "schema": "review-packet/2",
        "project": args.project,
        "task_id": args.task_id,
        "review_kind": args.review_kind,
        "base_ref": args.base,
        "merge_base": merge_base,
        "base_tree": base_tree,
        "head_sha": head_sha,
        "head_tree": head_tree,
        "branch": branch,
        "freeze_mode": args.freeze_mode,
        "worktree": worktree,
        "worktree_hash": worktree_hash,
        "diff_sha256": sha256(diff),
        "changed_files": files,
        "sensitive_paths": sensitive,
        "brief": brief,
        "test": test,
        "env_lock": env_lock,
        "gate": gate,
        "evidence": evidence,
        "blind": True,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "tool_version": TOOL_VERSION,
    }
    packet["packet_hash"] = sha256(canonical(packet))
    out = json.dumps(packet, indent=2, ensure_ascii=False) + "\n"
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(out)
        print(f"wrote {args.out} packet_hash={packet['packet_hash'][:16]}")
    else:
        sys.stdout.write(out)


def verify_pair(packet, verdict, repo=None, allow_verdict=None):
    packet = dict(packet)
    stored = packet.pop("packet_hash", None)
    if not stored:
        die("packet has no packet_hash")
    if packet.get("schema") != "review-packet/2":
        die(f"unsupported packet schema: {packet.get('schema')}")
    if sha256(canonical(packet)) != stored:
        die("packet_hash does not match packet content (packet was edited)")

    required = ["schema", "task_id", "packet_hash", "diff_sha256", "base_tree",
                "head_sha", "model", "review_kind", "verdict", "findings"]
    missing = [k for k in required if k not in verdict]
    if missing:
        die(f"verdict missing fields: {', '.join(missing)}")
    if verdict["schema"] != "review-verdict/2":
        die(f"unsupported verdict schema: {verdict['schema']}")
    if verdict["task_id"] != packet["task_id"]:
        die("verdict task_id does not match packet")
    if verdict["review_kind"] != packet["review_kind"]:
        die("verdict review_kind does not match packet")
    if verdict["packet_hash"] != stored:
        die("verdict packet_hash does not match packet")
    if verdict["diff_sha256"] != packet["diff_sha256"]:
        die("verdict diff_sha256 does not match packet")
    for key in ("base_tree", "head_sha"):
        if verdict[key] != packet[key]:
            die(f"verdict {key} does not match packet")

    if packet.get("worktree") == "provisional" and verdict["verdict"] == "PASS":
        die("provisional packet cannot PASS (dirty worktree at emit time)")

    allowed = {"PASS", "WARN", "FAIL", "NO_GO", "NO_DATA", "STALE"}
    if allow_verdict:
        allowed.update(allow_verdict.split(","))
    if verdict["verdict"] not in allowed:
        die(f"verdict '{verdict['verdict']}' not in {sorted(allowed)}")

    for i, finding in enumerate(verdict["findings"]):
        for key in ("id", "severity", "file", "evidence"):
            if not finding.get(key):
                die(f"finding[{i}] missing {key}")
        line = finding.get("line")
        repro = finding.get("repro")
        has_line = isinstance(line, int) and not isinstance(line, bool) and line > 0
        has_repro = isinstance(repro, str) and bool(repro.strip())
        if not has_line and not has_repro:
            die(f"finding[{i}] needs a positive line or a non-empty repro")
        if finding["severity"] not in ("high", "medium", "low"):
            die(f"finding[{i}] bad severity: {finding['severity']}")
        if finding.get("status") == "fixed" and not (finding.get("fail_first_commit")
                                                     or finding.get("fixed_evidence")):
            die(f"finding[{i}] status=fixed without fail_first_commit or fixed_evidence")
        if repo and finding.get("fail_first_commit"):
            git(repo, ["cat-file", "-e", f"{finding['fail_first_commit']}^{{commit}}"])

    return stored


def cmd_verify(args):
    packet = load_json(args.packet)
    verdict = load_json(args.verdict)
    stored = verify_pair(packet, verdict, args.repo, args.allow_verdict)
    print(f"OK packet_hash={stored[:16]} verdict={verdict['verdict']} "
          f"findings={len(verdict['findings'])}")


def ledger_entry(packet, verdict):
    return {
        "project": packet["project"],
        "task_id": packet["task_id"],
        "diff_sha256": packet["diff_sha256"],
        "base_tree": packet["base_tree"],
        "head_sha": packet["head_sha"],
        "brief_sha": (packet.get("brief") or {}).get("sha256"),
        "toolchain": (packet.get("env_lock") or {}).get("toolchain"),
        "corpus": (packet.get("gate") or {}).get("steps"),
        "model": verdict["model"],
        "review_kind": verdict["review_kind"],
        "verdict": verdict["verdict"],
        "packet_hash": packet["packet_hash"],
        "findings": len(verdict["findings"]),
        "false_positives": verdict.get("false_positives", 0),
        "rework": bool(verdict.get("rework")),
        "signed_at": verdict.get("signed_at") or datetime.now(timezone.utc).isoformat(),
    }


def cmd_ledger(args):
    if args.action == "append":
        packet = load_json(args.packet)
        verdict = load_json(args.verdict)
        verify_pair(packet, verdict, args.repo)
        entry = ledger_entry(packet, verdict)
        path = os.path.abspath(args.file or default_ledger(args.repo))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        line = (json.dumps(entry, sort_keys=True, ensure_ascii=False) + "\n").encode()
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            os.write(fd, line)
            os.fsync(fd)
        finally:
            os.close(fd)
        print(f"appended {entry['project']} {entry['verdict']} "
              f"diff={entry['diff_sha256'][:16]} model={entry['model']}")
        return

    path = args.file or default_ledger(args.repo)
    if not os.path.exists(path):
        die(f"ledger not found: {path}")
    rows = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    if args.diff_sha:
        rows = [r for r in rows if r["diff_sha256"].startswith(args.diff_sha)]
    if args.model:
        rows = [r for r in rows if args.model in r["model"]]
    if args.task_id:
        rows = [r for r in rows if r["task_id"] == args.task_id]
    for row in rows:
        print(f"{row['signed_at']} {row['project']} {row['verdict']:7} "
              f"{row['model']:24} {row['task_id']} {row['diff_sha256'][:16]}")
    print(f"{len(rows)} entr{'y' if len(rows) == 1 else 'ies'}")


def main():
    parser = argparse.ArgumentParser(prog="review_packet.py")
    sub = parser.add_subparsers(dest="cmd", required=True)

    emit = sub.add_parser("emit")
    emit.add_argument("--repo", default=".")
    emit.add_argument("--project", default="arduscope", choices=PROJECTS)
    emit.add_argument("--task-id", required=True)
    emit.add_argument("--review-kind", default="code", choices=["code", "evidence"])
    emit.add_argument("--base", help="base ref; omit to review the working tree")
    emit.add_argument("--head", help="head ref for a committed range (default HEAD)")
    emit.add_argument("--freeze-mode", default="branch", choices=["branch", "sha"])
    emit.add_argument("--brief")
    emit.add_argument("--test", help="JSON file with test evidence")
    emit.add_argument("--env", help="JSON file with env lock")
    emit.add_argument("--gate", help="JSON file with gate record")
    emit.add_argument("--evidence", help="JSON file with artifact manifest")
    emit.add_argument("--sensitive-regex")
    emit.add_argument("--out")
    emit.set_defaults(func=cmd_emit)

    verify = sub.add_parser("verify")
    verify.add_argument("--packet", required=True)
    verify.add_argument("--verdict", required=True)
    verify.add_argument("--allow-verdict", help="extra allowed verdict values, comma separated")
    verify.add_argument("--repo", help="repo path; checks fail_first_commit exists")
    verify.set_defaults(func=cmd_verify)

    ledger = sub.add_parser("ledger")
    ledger.add_argument("action", choices=["append", "query"])
    ledger.add_argument("--file", help="default: <git-common-dir>/review-ledger.jsonl")
    ledger.add_argument("--repo", default=".")
    ledger.add_argument("--packet")
    ledger.add_argument("--verdict")
    ledger.add_argument("--diff-sha")
    ledger.add_argument("--model")
    ledger.add_argument("--task-id")
    ledger.set_defaults(func=cmd_ledger)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
