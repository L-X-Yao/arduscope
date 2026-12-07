#!/usr/bin/env python3
"""Install, remove or report the review pre-push hook.

The hook is a dry-run check: it records whether the pushed head has a PASS
verdict in the review ledger and never blocks. The installed file is a small
shim, so tools/review_hook.py stays the code that runs and the hook follows
the checked-out tree.
"""
import argparse
import os
import subprocess
import sys

MARKER = "arduscope-review-hook"
HEADER = f"# {MARKER}: installed by tools/install_review_hook.py"
SHIM = f"""#!/bin/sh
{HEADER}
# Remove with: python3 tools/install_review_hook.py uninstall
root=$(git rev-parse --show-toplevel 2>/dev/null) || exit 0
tool="$root/tools/review_hook.py"
[ -f "$tool" ] || exit 0
command -v python3 >/dev/null 2>&1 || exit 0
python3 "$tool" "$@" || echo "{MARKER}: dry-run check failed; push continues" >&2
exit 0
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


def is_ours(path):
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return False
    return len(lines) >= 2 and lines[0] == "#!/bin/sh" and lines[1] == HEADER


def install(repo, force):
    target = hook_path(repo)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    backup = target + ".arduscope-backup"
    if os.path.exists(target) and not is_ours(target):
        if not force:
            die(f"{target} exists and is not the review hook; use --force to replace it")
        if os.path.exists(backup):
            die(f"{backup} exists; move it before forcing a second replacement")
        os.replace(target, backup)
    with open(target, "w", encoding="utf-8") as fh:
        fh.write(SHIM)
    os.chmod(target, 0o755)
    print(f"installed {target} (dry-run)")


def uninstall(repo):
    target = hook_path(repo)
    if not os.path.exists(target):
        print(f"no pre-push hook at {target}")
        return
    if not is_ours(target):
        die(f"{target} is not the review hook; leaving it in place")
    os.remove(target)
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
        print(f"installed (dry-run): {target}")
    else:
        print(f"other hook: {target}")


def main():
    parser = argparse.ArgumentParser(prog="install_review_hook.py")
    parser.add_argument("action", choices=["install", "uninstall", "status"])
    parser.add_argument("--repo", default=".")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    if args.action == "install":
        install(args.repo, args.force)
    elif args.action == "uninstall":
        uninstall(args.repo)
    else:
        status(args.repo)


if __name__ == "__main__":
    main()
