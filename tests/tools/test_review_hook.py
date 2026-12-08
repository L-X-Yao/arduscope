"""Review pre-push hook: ref parsing, ledger lookup, dry-run record, install.

The hook runs inside git's push path, so the tests drive it as git does: real
repositories under tmp_path, ref lines on stdin, and the record read back from
the git common dir.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import stat
import subprocess
import sys

import pytest

from tests import _gitrepo
from tests._repo import TOOLS_DIR

pytestmark = pytest.mark.fast

sys.path.insert(0, str(TOOLS_DIR))

import install_review_hook  # noqa: E402
import review_hook  # noqa: E402

HOOK = TOOLS_DIR / "review_hook.py"
INSTALLER = TOOLS_DIR / "install_review_hook.py"


def _repo(tmp_path, monkeypatch) -> str:
    _gitrepo.hermetic(monkeypatch)
    work = tmp_path / "work"
    _gitrepo.git(tmp_path, "init", "-q", "-b", "main", str(work))
    (work / "a.txt").write_text("one\n", encoding="utf-8")
    _gitrepo.git(work, "add", "a.txt")
    _gitrepo.git(work, "commit", "-q", "-m", "base")
    return str(work)


def _tool(script, *args, cwd):
    return subprocess.run([sys.executable, str(script), *args], cwd=cwd,
                          capture_output=True, text=True)


def test_read_refs_skips_deletes_and_bad_lines():
    sha_a, sha_b = "a" * 40, "b" * 40
    lines = io.StringIO(
        f"refs/heads/main {sha_a} refs/heads/main {'c' * 40}\n"
        f"(delete) {'0' * 40} refs/heads/old {'d' * 40}\n"
        "not a ref line\n"
        f"garbage {sha_b} refs/heads/main {'e' * 40}\n"
        f"refs/heads/main {'1' * 41} refs/heads/main {'f' * 40}\n"
        f"refs/heads/main {'6' * 40} refs/heads/main garbage\n"
        f"refs/heads/main {'7' * 40} refs/heads/main {'8' * 64}\n"
        f"(delete) {'9' * 40} refs/heads/old {'d' * 40}\n")

    refs = review_hook.read_refs(lines)

    assert refs == [{"local_ref": "refs/heads/main", "local_sha": sha_a,
                     "remote_ref": "refs/heads/main", "remote_sha": "c" * 40}]


def _entry(sha, verdict, model="step-5", project="arduscope",
           review_kind="code"):
    return {"project": project, "review_kind": review_kind,
            "head_sha": sha, "model": model, "verdict": verdict}


def _write_ledger(work, entries):
    path = os.path.join(work, ".git", "review-ledger.jsonl")
    with open(path, "w", encoding="utf-8") as fh:
        for entry in entries:
            fh.write(json.dumps(entry) + "\n")


def _set_mode(work, mode):
    with open(os.path.join(work, ".git", "review-hook-mode"), "w",
              encoding="utf-8") as fh:
        fh.write(mode + "\n")


def _run_hook(work, sha):
    stdin = f"refs/heads/main {sha} refs/heads/main {'c' * 40}\n"
    return subprocess.run([sys.executable, str(HOOK), "origin", "url"],
                          cwd=work, input=stdin, capture_output=True, text=True)


def _release_commit(work, old="0.0.1", new="0.0.2", extra=None,
                    comment="", new_prefix=""):
    src = os.path.join(work, "src", "arduscope")
    os.makedirs(src, exist_ok=True)
    version = os.path.join(src, "__init__.py")
    changelog = os.path.join(work, "CHANGELOG.md")
    with open(version, "w", encoding="utf-8") as fh:
        fh.write(f'__version__ = "{old}"{comment}\n')
    with open(changelog, "w", encoding="utf-8") as fh:
        fh.write("# Changelog\n\n## [Unreleased]\n")
    _gitrepo.git(work, "add", "src", "CHANGELOG.md")
    _gitrepo.git(work, "commit", "-q", "-m", "release shape")
    parent = _gitrepo.git(work, "rev-parse", "HEAD")
    with open(version, "w", encoding="utf-8") as fh:
        fh.write(f'{new_prefix}__version__ = "{new}"{comment}\n')
    with open(changelog, "w", encoding="utf-8") as fh:
        fh.write(f"# Changelog\n\n## [{new}] - 2026-12-08\n")
    _gitrepo.git(work, "add", "src", "CHANGELOG.md")
    if extra:
        with open(os.path.join(work, extra), "w", encoding="utf-8") as fh:
            fh.write("unreviewed\n")
        _gitrepo.git(work, "add", extra)
    _gitrepo.git(work, "commit", "-q", "-m", f"chore: release v{new}")
    return parent, _gitrepo.git(work, "rev-parse", "HEAD")


def test_complete_pass_requires_every_latest_verdict():
    sha = "a" * 40
    assert review_hook.complete_pass(
        [_entry(sha, "PASS"), _entry(sha, "PASS", model="kimi")], sha)
    assert not review_hook.complete_pass(
        [_entry(sha, "PASS"), _entry(sha, "FAIL", model="kimi")], sha)
    assert not review_hook.complete_pass([_entry(sha, "PASS", project="msc")], sha)
    assert not review_hook.complete_pass(
        [_entry(sha, "PASS", review_kind="evidence")], sha)
    assert not review_hook.complete_pass([_entry(sha, "PASS", model="  ")], sha)


def test_hook_records_dry_run_and_always_succeeds(tmp_path, monkeypatch):
    work = _repo(tmp_path, monkeypatch)
    passed_sha, other_sha = "a" * 40, "b" * 40
    ledger = os.path.join(work, ".git", "review-ledger.jsonl")
    with open(ledger, "w", encoding="utf-8") as fh:
        fh.write("[]\n")
        fh.write(json.dumps(_entry(passed_sha, "PASS")) + "\n")
    stdin = (f"refs/heads/main {passed_sha} refs/heads/main {'c' * 40}\n"
             f"refs/heads/main {other_sha} refs/heads/main {'d' * 40}\n")

    result = subprocess.run([sys.executable, str(HOOK), "origin", "url"],
                            cwd=work, input=stdin, capture_output=True, text=True)

    assert result.returncode == 0
    assert "PASS for" in result.stderr
    assert "no complete PASS" in result.stderr
    record_path = os.path.join(work, ".git", "review-hook-dryrun.jsonl")
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(record_path).st_mode) == 0o600
    records = [json.loads(line) for line in open(record_path, encoding="utf-8")]
    assert [record["result"] for record in records] == ["pass", "no_pass"]
    assert all(record["mode"] == "dry-run" for record in records)


def test_install_uninstall_round_trip(tmp_path, monkeypatch):
    work = _repo(tmp_path, monkeypatch)
    hook = os.path.join(work, ".git", "hooks", "pre-push")

    result = _tool(INSTALLER, "install", "--repo", work, cwd=work)
    assert result.returncode == 0, result.stderr
    assert install_review_hook.MARKER in open(hook, encoding="utf-8").read()
    if os.name == "posix":
        assert os.stat(hook).st_mode & 0o111

    result = _tool(INSTALLER, "install", "--repo", work, cwd=work)
    assert result.returncode == 0, result.stderr

    with open(hook, "w", encoding="utf-8") as fh:
        fh.write("#!/bin/sh\nexit 0\n")
    result = _tool(INSTALLER, "install", "--repo", work, cwd=work)
    assert result.returncode != 0
    assert "use --force" in result.stderr

    result = _tool(INSTALLER, "install", "--repo", work, "--force", cwd=work)
    assert result.returncode == 0, result.stderr
    backup = hook + ".arduscope-backup"
    assert "exit 0" in open(backup, encoding="utf-8").read()

    result = _tool(INSTALLER, "uninstall", "--repo", work, cwd=work)
    assert result.returncode == 0, result.stderr
    assert "exit 0" in open(hook, encoding="utf-8").read()
    assert not os.path.exists(backup)


def test_marker_text_alone_is_not_ours(tmp_path, monkeypatch):
    work = _repo(tmp_path, monkeypatch)
    hook = os.path.join(work, ".git", "hooks", "pre-push")
    os.makedirs(os.path.dirname(hook), exist_ok=True)
    with open(hook, "w", encoding="utf-8") as fh:
        fh.write(f"#!/bin/sh\n# {install_review_hook.MARKER}: another hook\n")

    result = _tool(INSTALLER, "install", "--repo", work, cwd=work)

    assert result.returncode != 0
    assert "use --force" in result.stderr


def test_exact_header_with_foreign_body_is_not_ours(tmp_path, monkeypatch):
    work = _repo(tmp_path, monkeypatch)
    hook = os.path.join(work, ".git", "hooks", "pre-push")
    os.makedirs(os.path.dirname(hook), exist_ok=True)
    with open(hook, "w", encoding="utf-8") as fh:
        fh.write(install_review_hook.SHIM + "exit 1\n")

    result = _tool(INSTALLER, "install", "--repo", work, cwd=work)

    assert result.returncode != 0
    assert "use --force" in result.stderr


def test_invalid_utf8_ledger_still_records(tmp_path, monkeypatch):
    work = _repo(tmp_path, monkeypatch)
    passed_sha = "a" * 40
    ledger = os.path.join(work, ".git", "review-ledger.jsonl")
    with open(ledger, "wb") as fh:
        fh.write(b"\xff\xfe not utf-8\n")
        fh.write(json.dumps(_entry(passed_sha, "PASS")).encode() + b"\n")
    stdin = f"refs/heads/main {passed_sha} refs/heads/main {'c' * 40}\n"

    result = subprocess.run([sys.executable, str(HOOK), "origin", "url"],
                            cwd=work, input=stdin, capture_output=True, text=True)

    assert result.returncode == 0
    record_path = os.path.join(work, ".git", "review-hook-dryrun.jsonl")
    records = [json.loads(line) for line in open(record_path, encoding="utf-8")]
    assert [record["result"] for record in records] == ["pass"]


def test_crlf_shim_is_recognized(tmp_path, monkeypatch):
    work = _repo(tmp_path, monkeypatch)
    hook = os.path.join(work, ".git", "hooks", "pre-push")
    result = _tool(INSTALLER, "install", "--repo", work, cwd=work)
    assert result.returncode == 0, result.stderr
    with open(hook, "rb") as fh:
        data = fh.read()
    with open(hook, "wb") as fh:
        fh.write(data.replace(b"\n", b"\r\n"))

    result = _tool(INSTALLER, "status", "--repo", work, cwd=work)
    assert "installed" in result.stdout

    result = _tool(INSTALLER, "uninstall", "--repo", work, cwd=work)
    assert result.returncode == 0, result.stderr
    assert not os.path.exists(hook)


def test_binary_foreign_hook_can_be_forced(tmp_path, monkeypatch):
    work = _repo(tmp_path, monkeypatch)
    hook = os.path.join(work, ".git", "hooks", "pre-push")
    os.makedirs(os.path.dirname(hook), exist_ok=True)
    original = b"\xff\xfe\x00binary\n"
    with open(hook, "wb") as fh:
        fh.write(original)

    result = _tool(INSTALLER, "install", "--repo", work, cwd=work)
    assert result.returncode != 0
    assert "use --force" in result.stderr

    result = _tool(INSTALLER, "install", "--repo", work, "--force", cwd=work)
    assert result.returncode == 0, result.stderr
    with open(hook + ".arduscope-backup", "rb") as fh:
        assert fh.read() == original


def test_unreadable_ledger_still_records(tmp_path, monkeypatch):
    work = _repo(tmp_path, monkeypatch)
    os.makedirs(os.path.join(work, ".git", "review-ledger.jsonl"))
    sha = "a" * 40
    stdin = f"refs/heads/main {sha} refs/heads/main {'c' * 40}\n"

    result = subprocess.run([sys.executable, str(HOOK), "origin", "url"],
                            cwd=work, input=stdin, capture_output=True, text=True)

    assert result.returncode == 0
    record_path = os.path.join(work, ".git", "review-hook-dryrun.jsonl")
    records = [json.loads(line) for line in open(record_path, encoding="utf-8")]
    assert [record["result"] for record in records] == ["ledger_error"]


def test_shim_never_blocks_on_tool_failure(tmp_path, monkeypatch):
    work = _repo(tmp_path, monkeypatch)
    result = _tool(INSTALLER, "install", "--repo", work, cwd=work)
    assert result.returncode == 0, result.stderr
    tools = os.path.join(work, "tools")
    os.makedirs(tools, exist_ok=True)
    with open(os.path.join(tools, "review_hook.py"), "w", encoding="utf-8") as fh:
        fh.write("raise SystemExit(1)\n")

    result = subprocess.run(["sh", os.path.join(work, ".git", "hooks", "pre-push"),
                             "origin", "url"], cwd=work, input="",
                            capture_output=True, text=True)

    assert result.returncode == 0
    assert "dry-run, push continues" in result.stderr


def test_block_mode_refuses_without_complete_pass(tmp_path, monkeypatch):
    work = _repo(tmp_path, monkeypatch)
    sha = "a" * 40
    _set_mode(work, "block")

    result = _run_hook(work, sha)

    assert result.returncode == 1
    assert "push blocked" in result.stderr
    record_path = os.path.join(work, ".git", "review-hook-dryrun.jsonl")
    record = json.loads(open(record_path, encoding="utf-8").readline())
    assert record["mode"] == "block"
    assert record["result"] == "no_pass"


def test_block_mode_allows_a_complete_pass(tmp_path, monkeypatch):
    work = _repo(tmp_path, monkeypatch)
    sha = "a" * 40
    _write_ledger(work, [_entry(sha, "PASS")])
    _set_mode(work, "block")

    result = _run_hook(work, sha)

    assert result.returncode == 0
    assert "PASS for" in result.stderr


def test_block_mode_refuses_a_latest_fail(tmp_path, monkeypatch):
    work = _repo(tmp_path, monkeypatch)
    sha = "a" * 40
    _write_ledger(work, [_entry(sha, "PASS"), _entry(sha, "FAIL")])
    _set_mode(work, "block")

    result = _run_hook(work, sha)

    assert result.returncode == 1
    assert "push blocked" in result.stderr


def test_release_commit_is_exempt_when_its_parent_passes(tmp_path, monkeypatch):
    work = _repo(tmp_path, monkeypatch)
    parent, sha = _release_commit(work)
    _write_ledger(work, [_entry(parent, "PASS")])
    _set_mode(work, "block")

    result = _run_hook(work, sha)

    assert result.returncode == 0
    assert "release commit" in result.stderr
    record_path = os.path.join(work, ".git", "review-hook-dryrun.jsonl")
    record = json.loads(open(record_path, encoding="utf-8").readline())
    assert record["result"] == "pass_release_exemption"
    assert record["parent"] == parent


def test_release_commit_without_parent_pass_is_blocked(tmp_path, monkeypatch):
    work = _repo(tmp_path, monkeypatch)
    _, sha = _release_commit(work)
    _set_mode(work, "block")

    result = _run_hook(work, sha)

    assert result.returncode == 1
    assert "push blocked" in result.stderr


def test_release_commit_with_a_trailing_comment_is_exempt(tmp_path, monkeypatch):
    work = _repo(tmp_path, monkeypatch)
    parent, sha = _release_commit(work, comment="  # keep")
    _write_ledger(work, [_entry(parent, "PASS")])
    _set_mode(work, "block")

    result = _run_hook(work, sha)

    assert result.returncode == 0, result.stderr


def test_release_with_an_extra_blank_line_is_blocked(tmp_path, monkeypatch):
    work = _repo(tmp_path, monkeypatch)
    parent, sha = _release_commit(work, new_prefix="\n")
    _write_ledger(work, [_entry(parent, "PASS")])
    _set_mode(work, "block")

    result = _run_hook(work, sha)

    assert result.returncode == 1
    assert "push blocked" in result.stderr


def test_release_decoy_assignment_is_blocked(tmp_path, monkeypatch):
    work = _repo(tmp_path, monkeypatch)
    src = os.path.join(work, "src", "arduscope")
    os.makedirs(src, exist_ok=True)
    version = os.path.join(src, "__init__.py")
    changelog = os.path.join(work, "CHANGELOG.md")
    with open(version, "w", encoding="utf-8") as fh:
        fh.write('"""Doc."""\n__version__ = "0.0.1"\n')
    with open(changelog, "w", encoding="utf-8") as fh:
        fh.write("# Changelog\n\n## [Unreleased]\n")
    _gitrepo.git(work, "add", "src", "CHANGELOG.md")
    _gitrepo.git(work, "commit", "-q", "-m", "release shape")
    parent = _gitrepo.git(work, "rev-parse", "HEAD")
    with open(version, "w", encoding="utf-8") as fh:
        fh.write('"""Doc: __version__ = "9.9.9" is old."""\n'
                 '__version__ = "0.0.1"\n')
    with open(changelog, "w", encoding="utf-8") as fh:
        fh.write("# Changelog\n\n## [0.0.2] - 2026-12-08\n")
    _gitrepo.git(work, "add", "src", "CHANGELOG.md")
    _gitrepo.git(work, "commit", "-q", "-m", "chore: release v0.0.2")
    sha = _gitrepo.git(work, "rev-parse", "HEAD")
    _write_ledger(work, [_entry(parent, "PASS")])
    _set_mode(work, "block")

    result = _run_hook(work, sha)

    assert result.returncode == 1
    assert "push blocked" in result.stderr


def test_release_subject_with_an_unreviewed_file_is_blocked(tmp_path, monkeypatch):
    work = _repo(tmp_path, monkeypatch)
    parent, sha = _release_commit(work, extra="extra.py")
    _write_ledger(work, [_entry(parent, "PASS")])
    _set_mode(work, "block")

    result = _run_hook(work, sha)

    assert result.returncode == 1
    assert "push blocked" in result.stderr


def test_block_mode_refuses_an_unreadable_ledger(tmp_path, monkeypatch):
    work = _repo(tmp_path, monkeypatch)
    os.makedirs(os.path.join(work, ".git", "review-ledger.jsonl"))
    _set_mode(work, "block")

    result = _run_hook(work, "a" * 40)

    assert result.returncode == 1
    assert "ledger unreadable" in result.stderr


def test_partial_ledger_read_is_not_a_complete_read(tmp_path, monkeypatch):
    path = tmp_path / "review-ledger.jsonl"
    path.write_text("x\n", encoding="utf-8")

    class Fails:
        first = True

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def __iter__(self):
            return self

        def __next__(self):
            if self.first:
                self.first = False
                return json.dumps(_entry("a" * 40, "PASS")) + "\n"
            raise OSError("read failed")

    monkeypatch.setattr("builtins.open", lambda *args, **kwargs: Fails())
    entries, ok = review_hook.ledger_entries(str(path))

    assert len(entries) == 1
    assert ok is False


def test_shim_blocks_when_git_itself_fails(tmp_path, monkeypatch):
    work = _repo(tmp_path, monkeypatch)
    result = _tool(INSTALLER, "install", "--repo", work, cwd=work)
    assert result.returncode == 0, result.stderr
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "git"
    fake.write_text("#!/bin/sh\necho /tmp/not-a-repo\nexit 1\n", encoding="utf-8")
    fake.chmod(0o755)
    env = {**os.environ, "PATH": str(bindir) + os.pathsep + os.environ["PATH"]}

    result = subprocess.run(["sh", os.path.join(work, ".git", "hooks", "pre-push"),
                             "origin", "url"], cwd=work, input="",
                            capture_output=True, text=True, env=env)

    assert result.returncode == 1
    assert "cannot locate the git common dir" in result.stderr


def test_empty_mode_file_blocks_when_the_tool_is_missing(tmp_path, monkeypatch):
    work = _repo(tmp_path, monkeypatch)
    result = _tool(INSTALLER, "install", "--repo", work, cwd=work)
    assert result.returncode == 0, result.stderr
    with open(os.path.join(work, ".git", "review-hook-mode"), "w",
              encoding="utf-8"):
        pass

    result = subprocess.run(["sh", os.path.join(work, ".git", "hooks", "pre-push"),
                             "origin", "url"], cwd=work, input="",
                            capture_output=True, text=True)

    assert result.returncode == 1


def test_shim_blocks_when_the_common_dir_is_unavailable(tmp_path, monkeypatch):
    work = _repo(tmp_path, monkeypatch)
    result = _tool(INSTALLER, "install", "--repo", work, cwd=work)
    assert result.returncode == 0, result.stderr
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    shutil.copy(os.path.join(work, ".git", "hooks", "pre-push"),
                elsewhere / "pre-push")

    result = subprocess.run(["sh", str(elsewhere / "pre-push"), "origin", "url"],
                            cwd=elsewhere, input="", capture_output=True, text=True)

    assert result.returncode == 1
    assert "cannot locate the git common dir" in result.stderr


def test_main_blocks_when_the_common_dir_is_unknown(monkeypatch):
    monkeypatch.setattr(review_hook, "git_common_dir", lambda: None)

    assert review_hook.main(["hook"]) == 1


def test_installer_writes_and_removes_the_mode(tmp_path, monkeypatch):
    work = _repo(tmp_path, monkeypatch)
    mode_file = os.path.join(work, ".git", "review-hook-mode")

    result = _tool(INSTALLER, "install", "--repo", work, "--mode", "block",
                   cwd=work)
    assert result.returncode == 0, result.stderr
    assert open(mode_file, encoding="utf-8").read().strip() == "block"

    result = _tool(INSTALLER, "status", "--repo", work, cwd=work)
    assert "mode block" in result.stdout

    result = _tool(INSTALLER, "uninstall", "--repo", work, cwd=work)
    assert result.returncode == 0, result.stderr
    assert not os.path.exists(mode_file)


def test_uninstall_leaves_a_foreign_hook(tmp_path, monkeypatch):
    work = _repo(tmp_path, monkeypatch)
    hook = os.path.join(work, ".git", "hooks", "pre-push")
    os.makedirs(os.path.dirname(hook), exist_ok=True)
    with open(hook, "w", encoding="utf-8") as fh:
        fh.write("#!/bin/sh\nexit 0\n")

    result = _tool(INSTALLER, "uninstall", "--repo", work, cwd=work)

    assert result.returncode != 0
    assert "not the review hook" in result.stderr
    assert os.path.exists(hook)
