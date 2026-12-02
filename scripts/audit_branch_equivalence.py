"""Conservative patch-equivalence audit for historical Git branches.

This tool never mutates refs. A branch is only classified safe-to-delete when
all non-merge commits are patch-equivalent to the base and there are no merge
commits in its unique history. Ambiguous history is preserved.
"""
from __future__ import annotations

import argparse
import json
import subprocess
from collections.abc import Sequence
from dataclasses import asdict, dataclass


@dataclass(frozen=True, slots=True)
class BranchAudit:
    branch: str
    head_sha: str
    merge_base: str | None
    commits_ahead: int | None
    patch_equivalent_commits: tuple[str, ...]
    unique_commits: tuple[str, ...]
    merge_commits: tuple[str, ...]
    unclassified_commits: int
    disposition: str
    deletion_command: str | None


def _git(*arguments: str) -> str:
    completed = subprocess.run(
        ["git", *arguments],
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


def _normalize_ref(ref: str) -> str:
    return ref.removeprefix("origin/").removeprefix("refs/heads/")


def _cherry_status(base_ref: str, branch_ref: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    output = _git("cherry", base_ref, branch_ref)
    equivalent: list[str] = []
    unique: list[str] = []
    for line in output.splitlines():
        status, separator, commit = line.partition(" ")
        if not separator or status not in {"-", "+"} or not commit:
            raise RuntimeError(f"unexpected git cherry output: {line!r}")
        (equivalent if status == "-" else unique).append(commit)
    return tuple(equivalent), tuple(unique)


def audit_branch(base_ref: str, branch_ref: str) -> BranchAudit:
    head_sha = _git("rev-parse", branch_ref)
    if _normalize_ref(base_ref) == _normalize_ref(branch_ref):
        return BranchAudit(
            branch=branch_ref,
            head_sha=head_sha,
            merge_base=head_sha,
            commits_ahead=0,
            patch_equivalent_commits=(),
            unique_commits=(),
            merge_commits=(),
            unclassified_commits=0,
            disposition="protected-base",
            deletion_command=None,
        )

    merge_base_result = subprocess.run(
        ["git", "merge-base", base_ref, branch_ref],
        check=False,
        capture_output=True,
        text=True,
    )
    if merge_base_result.returncode != 0:
        return BranchAudit(
            branch=branch_ref,
            head_sha=head_sha,
            merge_base=None,
            commits_ahead=None,
            patch_equivalent_commits=(),
            unique_commits=(),
            merge_commits=(),
            unclassified_commits=0,
            disposition="unresolved-no-common-ancestor",
            deletion_command=None,
        )

    merge_base = merge_base_result.stdout.strip()
    ahead = int(_git("rev-list", "--count", f"{base_ref}..{branch_ref}"))
    merge_commits_text = _git("rev-list", "--merges", f"{base_ref}..{branch_ref}")
    merge_commits = tuple(merge_commits_text.splitlines()) if merge_commits_text else ()
    equivalent, unique = _cherry_status(base_ref, branch_ref)
    non_merge_count = int(
        _git("rev-list", "--no-merges", "--count", f"{base_ref}..{branch_ref}")
    )
    unclassified_commits = non_merge_count - len(equivalent) - len(unique)

    if merge_commits:
        disposition = "preserve-unresolved-merge-history"
    elif unclassified_commits:
        disposition = "preserve-unresolved-unclassified-commits"
    elif unique:
        disposition = "preserve-unique-patches"
    else:
        disposition = "safe-to-delete"

    command = None
    if disposition == "safe-to-delete":
        branch_name = _normalize_ref(branch_ref)
        command = (
            "gh api --method DELETE "
            f"repos/mojtaba-arvin/data-to-decision-copilot/git/refs/heads/{branch_name}"
        )

    return BranchAudit(
        branch=branch_ref,
        head_sha=head_sha,
        merge_base=merge_base,
        commits_ahead=ahead,
        patch_equivalent_commits=equivalent,
        unique_commits=unique,
        merge_commits=merge_commits,
        unclassified_commits=unclassified_commits,
        disposition=disposition,
        deletion_command=command,
    )


def discover_remote_branches(base_ref: str) -> tuple[str, ...]:
    output = _git(
        "for-each-ref",
        "--format=%(refname:short)",
        "refs/remotes/origin",
    )
    branches = []
    for ref in output.splitlines():
        if not ref or ref == "origin/HEAD":
            continue
        if _normalize_ref(ref) == _normalize_ref(base_ref):
            continue
        branches.append(ref)
    return tuple(sorted(branches))


def audit_branches(base_ref: str, branch_refs: Sequence[str]) -> tuple[BranchAudit, ...]:
    return tuple(audit_branch(base_ref, branch) for branch in sorted(set(branch_refs)))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="origin/main", help="Base ref to compare against")
    parser.add_argument(
        "--branch",
        action="append",
        dest="branches",
        help="Branch ref to audit; repeat to select multiple refs (default: all origin refs)",
    )
    args = parser.parse_args()
    branches = tuple(args.branches) if args.branches else discover_remote_branches(args.base)
    audits = audit_branches(args.base, branches)
    print(json.dumps([asdict(item) for item in audits], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
