#!/usr/bin/env python3
"""Install, remove or report the review pre-push hook.

The hook has two modes. `dry-run`, the default, records the result and never
blocks. `block` refuses a push without a complete PASS, except a release
commit whose parent holds it. The mode lives in
`<git-common-dir>/review-hook-mode`; the installed file is a small shim, so
tools/review_hook.py stays the code that runs and the hook follows the
checked-out tree.
"""
import argparse
import os
import subprocess
import sys

MARKER = "arduscope-review-hook"
HEADER = f"# {MARKER}: installed by tools/install_review_hook.py"
MODES = ("dry-run", "block")
SHIM = f"""#!/bin/sh
{HEADER}
# Remove with: python3 tools/install_review_hook.py uninstall
if ! common=$(git rev-parse --git-common-dir 2>/dev/null); then
    echo "{MARKER}: cannot locate the git common dir; push blocked" >&2
    exit 1
fi
if [ -z "$common" ]; then
    echo "{MARKER}: cannot locate the git common dir; push blocked" >&2
    exit 1
fi
mode_file="$common/review-hook-mode"
if [ ! -e "$mode_file" ]; then
    mode=dry-run
else
    if [ ! -r "$mode_file" ]; then
        echo "{MARKER}: cannot read the review hook mode; push blocked" >&2
        exit 1
    fi
    if ! mode=$(cat "$mode_file" 2>/dev/null); then
        echo "{MARKER}: cannot read the review hook mode; push blocked" >&2
        exit 1
    fi
    case "$mode" in
        dry-run|block) ;;
        *) mode=block ;;
    esac
fi
fail() {{ [ "$mode" = "block" ] && exit 1; exit 0; }}
root=$(git rev-parse --show-toplevel 2>/dev/null) || fail
tool="$root/tools/review_hook.py"
[ -f "$tool" ] || fail
command -v python3 >/dev/null 2>&1 || fail
python3 "$tool" "$@"
status=$?
if [ $status -ne 0 ] && [ "$mode" != "block" ]; then
    echo "{MARKER}: check failed; dry-run, push continues" >&2
    exit 0
fi
exit $status
"""


def die(message):
    sys.stderr.write(f"FAIL review hook: {message}\n")
    raise SystemExit(1)


def git_common_dir(repo):
    result = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=repo,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode != 0:
        die(f"not a git repository: {repo}")
    path = result.stdout.decode().strip()
    if not os.path.isabs(path):
        path = os.path.join(repo, path)
    return os.path.abspath(path)


def hook_path(repo):
    return os.path.join(git_common_dir(repo), "hooks", "pre-push")


def mode_path(repo):
    return os.path.join(git_common_dir(repo), "review-hook-mode")


def current_mode(repo):
    try:
        with open(mode_path(repo), encoding="utf-8") as fh:
            mode = fh.read().strip()
    except OSError:
        return "dry-run"
    return mode if mode in MODES else "block"


def is_ours(path):
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return False
    return data.replace(b"\r\n", b"\n") == SHIM.encode("utf-8")


def install(repo, force, mode=None):
    target = hook_path(repo)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    backup = target + ".arduscope-backup"
    if os.path.exists(target) and not is_ours(target):
        if not force:
            die(f"{target} exists and is not the review hook; use --force to replace it")
        if os.path.exists(backup):
            die(f"{backup} exists; move it before forcing a second replacement")
        os.replace(target, backup)
    with open(target, "wb") as fh:
        fh.write(SHIM.encode("utf-8"))
    os.chmod(target, 0o755)
    if mode is not None:
        with open(mode_path(repo), "w", encoding="utf-8") as fh:
            fh.write(mode + "\n")
    print(f"installed {target} (mode {current_mode(repo)})")


def uninstall(repo):
    target = hook_path(repo)
    if not os.path.exists(target):
        print(f"no pre-push hook at {target}")
        return
    if not is_ours(target):
        die(f"{target} is not the review hook; leaving it in place")
    os.remove(target)
    try:
        os.remove(mode_path(repo))
    except OSError:
        pass
    backup = target + ".arduscope-backup"
    if os.path.exists(backup):
        os.replace(backup, target)
        print(f"removed {target}; restored {backup}")
    else:
        print(f"removed {target}")


def status(repo):
    target = hook_path(repo)
    if not os.path.exists(target):
        print(f"absent: {target}")
    elif is_ours(target):
        print(f"installed (mode {current_mode(repo)}): {target}")
    else:
        print(f"other hook: {target}")


def main():
    parser = argparse.ArgumentParser(prog="install_review_hook.py")
    parser.add_argument("action", choices=["install", "uninstall", "status"])
    parser.add_argument("--repo", default=".")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--mode", choices=MODES)
    args = parser.parse_args()
    if args.action == "install":
        install(args.repo, args.force, args.mode)
    elif args.action == "uninstall":
        uninstall(args.repo)
    else:
        status(args.repo)


if __name__ == "__main__":
    main()
