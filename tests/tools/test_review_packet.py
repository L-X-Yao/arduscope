"""Review packet tool: emit, verify and the ledger.

The packet binds a verdict to one diff. These tests run the CLI against
real throwaway repositories, so the git plumbing is exercised rather than
mocked: a packet that verifies here was emitted the way a batch will use it.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys

import pytest

from tests import _gitrepo
from tests._repo import REPO_ROOT, TOOLS_DIR

pytestmark = pytest.mark.fast

TOOL = TOOLS_DIR / "review_packet.py"
TASK = "arduscope-2026-12-07-test"


def _tool(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(TOOL), *args], cwd=REPO_ROOT,
                          capture_output=True, text=True)


def _repo(tmp_path, monkeypatch) -> tuple:
    _gitrepo.hermetic(monkeypatch)
    work = tmp_path / "work"
    _gitrepo.git(tmp_path, "init", "-q", "-b", "main", str(work))
    (work / "a.txt").write_text("one\n", encoding="utf-8")
    _gitrepo.git(work, "add", "a.txt")
    _gitrepo.git(work, "commit", "-q", "-m", "base")
    base = _gitrepo.git(work, "rev-parse", "HEAD")
    (work / "a.txt").write_text("two\n", encoding="utf-8")
    _gitrepo.git(work, "add", "a.txt")
    _gitrepo.git(work, "commit", "-q", "-m", "change")
    return work, base


def _emit(work, base, tmp_path, extra=()) -> dict:
    out = tmp_path / "packet.json"
    result = _tool("emit", "--repo", str(work), "--base", base,
                   "--task-id", TASK, "--out", str(out), *extra)
    assert result.returncode == 0, result.stderr
    return json.loads(out.read_text(encoding="utf-8"))


def _verdict(packet: dict, **overrides) -> dict:
    verdict = {
        "schema": "review-verdict/2",
        "task_id": packet["task_id"],
        "packet_hash": packet["packet_hash"],
        "diff_sha256": packet["diff_sha256"],
        "base_tree": packet["base_tree"],
        "head_sha": packet["head_sha"],
        "model": "step-5",
        "session": "test",
        "review_kind": packet["review_kind"],
        "findings": [],
        "false_positives": 0,
        "rework": False,
        "verdict": "PASS",
        "signed_at": "2026-12-07T00:00:00+00:00",
    }
    verdict.update(overrides)
    return verdict


def _write(path, value) -> str:
    path.write_text(json.dumps(value), encoding="utf-8")
    return str(path)


def test_verify_accepts_bound_verdict(tmp_path, monkeypatch):
    work, base = _repo(tmp_path, monkeypatch)
    packet = _emit(work, base, tmp_path)
    verdict = _write(tmp_path / "verdict.json", _verdict(packet))

    result = _tool("verify", "--packet", str(tmp_path / "packet.json"),
                   "--verdict", verdict)

    assert result.returncode == 0, result.stderr
    assert "OK packet_hash=" in result.stdout
    assert packet["worktree"] == "clean"
    assert packet["changed_files"] == ["a.txt"]


def test_verify_rejects_edited_packet(tmp_path, monkeypatch):
    work, base = _repo(tmp_path, monkeypatch)
    packet = _emit(work, base, tmp_path)
    packet["branch"] = "edited"
    packet_path = _write(tmp_path / "packet-edited.json", packet)
    verdict = _write(tmp_path / "verdict.json", _verdict(packet))

    result = _tool("verify", "--packet", packet_path, "--verdict", verdict)

    assert result.returncode != 0
    assert "packet was edited" in result.stderr


def test_provisional_packet_cannot_pass(tmp_path, monkeypatch):
    work, _ = _repo(tmp_path, monkeypatch)
    (work / "dirty.txt").write_text("uncommitted\n", encoding="utf-8")
    out = tmp_path / "packet.json"
    result = _tool("emit", "--repo", str(work), "--task-id", TASK, "--out", str(out))
    assert result.returncode == 0, result.stderr
    packet = json.loads(out.read_text(encoding="utf-8"))
    assert packet["worktree"] == "provisional"
    verdict = _write(tmp_path / "verdict.json", _verdict(packet))

    result = _tool("verify", "--packet", str(out), "--verdict", verdict)

    assert result.returncode != 0
    assert "provisional packet cannot PASS" in result.stderr


def test_fixed_finding_needs_evidence(tmp_path, monkeypatch):
    work, base = _repo(tmp_path, monkeypatch)
    packet = _emit(work, base, tmp_path)
    finding = {"id": "M1", "severity": "medium", "file": "a.txt", "line": 1,
               "evidence": "claim", "status": "fixed"}
    verdict = _write(tmp_path / "verdict.json",
                     _verdict(packet, findings=[finding]))

    result = _tool("verify", "--packet", str(tmp_path / "packet.json"),
                   "--verdict", verdict)
    assert result.returncode != 0
    assert "without fail_first_commit or fixed_evidence" in result.stderr

    finding["fail_first_commit"] = base
    verdict = _write(tmp_path / "verdict.json",
                     _verdict(packet, findings=[finding]))
    result = _tool("verify", "--packet", str(tmp_path / "packet.json"),
                   "--verdict", verdict, "--repo", str(work))
    assert result.returncode == 0, result.stderr


def test_verdict_must_bind_packet_head(tmp_path, monkeypatch):
    work, base = _repo(tmp_path, monkeypatch)
    packet = _emit(work, base, tmp_path)
    verdict = _write(tmp_path / "verdict.json",
                     _verdict(packet, head_sha="0" * 40))

    result = _tool("verify", "--packet", str(tmp_path / "packet.json"),
                   "--verdict", verdict)

    assert result.returncode != 0
    assert "head_sha does not match packet" in result.stderr


def test_emit_rejects_secret_material(tmp_path, monkeypatch):
    work, base = _repo(tmp_path, monkeypatch)
    secret = "0123456789" + "abcdef0123"
    (work / "settings.txt").write_text(f"token = '{secret}'\n", encoding="utf-8")
    _gitrepo.git(work, "add", "settings.txt")
    _gitrepo.git(work, "commit", "-q", "-m", "settings")

    result = _tool("emit", "--repo", str(work), "--base", base,
                   "--task-id", TASK, "--out", str(tmp_path / "packet.json"))

    assert result.returncode != 0
    assert "possible secrets" in result.stderr


def test_ledger_defaults_to_git_common_dir_and_is_private(tmp_path, monkeypatch):
    work, base = _repo(tmp_path, monkeypatch)
    packet = _emit(work, base, tmp_path)
    verdict = _write(tmp_path / "verdict.json", _verdict(packet))

    result = _tool("ledger", "append", "--repo", str(work),
                   "--packet", str(tmp_path / "packet.json"), "--verdict", verdict)

    assert result.returncode == 0, result.stderr
    ledger = work / ".git" / "review-ledger.jsonl"
    assert ledger.exists()
    if os.name == "posix":
        assert stat.S_IMODE(ledger.stat().st_mode) == 0o600
    entry = json.loads(ledger.read_text(encoding="utf-8").splitlines()[0])
    assert entry["task_id"] == TASK
    assert entry["verdict"] == "PASS"
    assert entry["model"] == "step-5"

    query = _tool("ledger", "query", "--repo", str(work), "--task-id", TASK)
    assert query.returncode == 0, query.stderr
    assert "1 entry" in query.stdout


def test_verify_checks_verdict_identity(tmp_path, monkeypatch):
    work, base = _repo(tmp_path, monkeypatch)
    packet = _emit(work, base, tmp_path)
    for key, value in (("schema", "review-verdict/1"),
                       ("task_id", "another-task"),
                       ("review_kind", "evidence")):
        verdict = _write(tmp_path / "verdict.json", _verdict(packet, **{key: value}))
        result = _tool("verify", "--packet", str(tmp_path / "packet.json"),
                       "--verdict", verdict)
        assert result.returncode != 0, key
        assert key in result.stderr, key


def test_finding_requires_line_or_repro(tmp_path, monkeypatch):
    work, base = _repo(tmp_path, monkeypatch)
    packet = _emit(work, base, tmp_path)
    finding = {"id": "M1", "severity": "medium", "file": "a.txt", "evidence": "claim"}
    verdict = _write(tmp_path / "verdict.json",
                     _verdict(packet, findings=[finding]))

    result = _tool("verify", "--packet", str(tmp_path / "packet.json"),
                   "--verdict", verdict)
    assert result.returncode != 0
    assert "needs a positive line or a non-empty repro" in result.stderr

    finding["line"] = ""
    verdict = _write(tmp_path / "verdict.json",
                     _verdict(packet, findings=[finding]))
    result = _tool("verify", "--packet", str(tmp_path / "packet.json"),
                   "--verdict", verdict)
    assert result.returncode != 0
    assert "needs a positive line or a non-empty repro" in result.stderr

    finding.pop("line")
    finding["repro"] = "   "
    verdict = _write(tmp_path / "verdict.json",
                     _verdict(packet, findings=[finding]))
    result = _tool("verify", "--packet", str(tmp_path / "packet.json"),
                   "--verdict", verdict)
    assert result.returncode != 0
    assert "needs a positive line or a non-empty repro" in result.stderr

    finding["repro"] = "run the tool on a two-commit repository"
    verdict = _write(tmp_path / "verdict.json",
                     _verdict(packet, findings=[finding]))
    result = _tool("verify", "--packet", str(tmp_path / "packet.json"),
                   "--verdict", verdict)
    assert result.returncode == 0, result.stderr


def test_ledger_append_verifies_before_writing(tmp_path, monkeypatch):
    work, base = _repo(tmp_path, monkeypatch)
    packet = _emit(work, base, tmp_path)
    verdict = _write(tmp_path / "verdict.json",
                     _verdict(packet, head_sha="0" * 40))

    result = _tool("ledger", "append", "--repo", str(work),
                   "--packet", str(tmp_path / "packet.json"), "--verdict", verdict)

    assert result.returncode != 0
    assert "head_sha does not match packet" in result.stderr
    assert not (work / ".git" / "review-ledger.jsonl").exists()


def test_hidden_untracked_file_still_makes_the_packet_provisional(tmp_path, monkeypatch):
    work, _ = _repo(tmp_path, monkeypatch)
    _gitrepo.git(work, "config", "status.showUntrackedFiles", "no")
    (work / "eligible.txt").write_text("uncommitted\n", encoding="utf-8")
    out = tmp_path / "packet.json"
    result = _tool("emit", "--repo", str(work), "--task-id", TASK, "--out", str(out))
    assert result.returncode == 0, result.stderr
    packet = json.loads(out.read_text(encoding="utf-8"))

    assert packet["worktree"] == "provisional"
    assert packet["worktree_hash"] != "clean"
    assert packet["changed_files"] == ["eligible.txt"]


def test_working_tree_rename_and_modification_paths(tmp_path, monkeypatch):
    work, _ = _repo(tmp_path, monkeypatch)
    (work / "old.txt").write_text("x\n", encoding="utf-8")
    _gitrepo.git(work, "add", "old.txt")
    _gitrepo.git(work, "commit", "-q", "-m", "old")
    _gitrepo.git(work, "mv", "old.txt", "new.txt")
    (work / "a.txt").write_text("three\n", encoding="utf-8")

    out = tmp_path / "packet.json"
    result = _tool("emit", "--repo", str(work), "--task-id", TASK, "--out", str(out))
    assert result.returncode == 0, result.stderr
    packet = json.loads(out.read_text(encoding="utf-8"))

    assert "new.txt" in packet["changed_files"]
    assert "a.txt" in packet["changed_files"]
    assert not any(" -> " in path for path in packet["changed_files"])


def test_untracked_secret_is_scanned(tmp_path, monkeypatch):
    work, _ = _repo(tmp_path, monkeypatch)
    secret = "0123456789" + "abcdef0123"
    (work / "settings.txt").write_text(f"token = '{secret}'\n", encoding="utf-8")

    result = _tool("emit", "--repo", str(work), "--task-id", TASK,
                   "--out", str(tmp_path / "packet.json"))

    assert result.returncode != 0
    assert "possible secrets" in result.stderr


def test_worktree_hash_ignores_gitignored_files(tmp_path, monkeypatch):
    _gitrepo.hermetic(monkeypatch)
    work = tmp_path / "work"
    _gitrepo.git(tmp_path, "init", "-q", "-b", "main", str(work))
    (work / ".gitignore").write_text("*.log\n", encoding="utf-8")
    (work / "tracked.txt").write_text("base\n", encoding="utf-8")
    _gitrepo.git(work, "add", ".gitignore", "tracked.txt")
    _gitrepo.git(work, "commit", "-q", "-m", "base")
    (work / "eligible.txt").write_text("one\n", encoding="utf-8")
    (work / "ignored.log").write_text("a\n", encoding="utf-8")

    def emit() -> dict:
        out = tmp_path / "packet.json"
        result = _tool("emit", "--repo", str(work), "--task-id", TASK,
                       "--out", str(out))
        assert result.returncode == 0, result.stderr
        return json.loads(out.read_text(encoding="utf-8"))

    first = emit()
    (work / "ignored.log").write_text("b\n", encoding="utf-8")
    second = emit()
    (work / "eligible.txt").write_text("two\n", encoding="utf-8")
    third = emit()

    assert first["worktree_hash"] == second["worktree_hash"]
    assert third["worktree_hash"] != second["worktree_hash"]
