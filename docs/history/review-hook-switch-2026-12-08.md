# Review hook switch, 2026-12-08

Point-in-time record: the pre-push review check was switched from `dry-run`
to `block` after the v0.17.0 release, its first real-push e2e.

## Evidence before the switch

- v0.17.0 (tag/release commit `d492092`, code `1d3a535`) was released
  through `tools/release.py`; the ledger held PASS for `1d3a535` from
  `step-5` and `kimi-k3.1-pro`, and the full gate passed with 0 corpus
  changes.
- The dry-run hook saw `d492092` on `refs/heads/main` and on
  `refs/tags/v0.17.0` with no ledger PASS, because `release.py` creates that
  commit after the reviewed head. It recorded `no_pass` and the push
  continued.
- That observation set the exemption: a `chore: release vX.Y.Z` commit is
  accepted when its parent holds the complete PASS.

## Switch

- Mode file: `<git-common-dir>/review-hook-mode` contains `block`.
- The blocking predicate matches `release.py`: project `arduscope`,
  review_kind `code`, a non-empty string model, and every reviewer's latest
  verdict PASS.
- A check error fails closed; a missing tool or interpreter in block mode
  refuses the push.
- Rollback: `python3 tools/install_review_hook.py install --mode dry-run`,
  or `uninstall`.

The mode file and the installed hook live outside git; this record is the
repository copy of the switch.
