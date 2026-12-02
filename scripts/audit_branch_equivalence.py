"""Conservative exact-patch audit for historical Git branches.

This tool never mutates refs. A branch is only classified safe-to-delete when
every non-merge commit has a non-empty, byte-identical patch on the base and
there are no merge commits in its unique history. Ambiguous history is kept.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from collections.abc import Sequence
from dataclasses import asdict, dataclass


@dataclass(frozen=True, slots=True)
class BranchAudit:
    branch: str
    head_sha: str
    merge_base: str | None
    commits_ahead: int | None
    commits_behind: int | None
    associated_issue: int | None
    patch_equivalent_commits: tuple[str, ...]
    unique_commits: tuple[str, ...]
    merge_commits: tuple[str, ...]
    unclassified_commits: int
    tree_matches_base: bool | None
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


def _patch_digest(commit: str) -> str | None:
    parent = _git("rev-parse", f"{commit}^")
    patch = subprocess.run(
        [
            "git",
            "diff",
            "--binary",
            "--full-index",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            parent,
            commit,
        ],
        check=True,
        capture_output=True,
    ).stdout
    if not patch:
        return None
    return hashlib.sha256(patch).hexdigest()


def audit_branch(
    base_ref: str,
    branch_ref: str,
    patch_cache: dict[str, str | None] | None = None,
) -> BranchAudit:
    head_sha = _git("rev-parse", branch_ref)
    if _normalize_ref(base_ref) == _normalize_ref(branch_ref):
        return BranchAudit(
            branch=branch_ref,
            head_sha=head_sha,
            merge_base=head_sha,
            commits_ahead=0,
            commits_behind=0,
            associated_issue=None,
            patch_equivalent_commits=(),
            unique_commits=(),
            merge_commits=(),
            unclassified_commits=0,
            tree_matches_base=True,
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
            commits_behind=None,
            associated_issue=None,
            patch_equivalent_commits=(),
            unique_commits=(),
            merge_commits=(),
            unclassified_commits=0,
            tree_matches_base=None,
            disposition="unresolved-no-common-ancestor",
            deletion_command=None,
        )

    merge_base = merge_base_result.stdout.strip()
    ahead = int(_git("rev-list", "--count", f"{base_ref}..{branch_ref}"))
    behind = int(_git("rev-list", "--count", f"{branch_ref}..{base_ref}"))
    issue_match = re.search(r"issue-(\d+)", branch_ref)
    associated_issue = int(issue_match.group(1)) if issue_match else None
    base_tree = _git("rev-parse", f"{base_ref}^{{tree}}")
    branch_tree = _git("rev-parse", f"{branch_ref}^{{tree}}")
    tree_matches_base = branch_tree == base_tree
    merge_commits_text = _git("rev-list", "--merges", f"{base_ref}..{branch_ref}")
    merge_commits = tuple(merge_commits_text.splitlines()) if merge_commits_text else ()

    base_text = _git("rev-list", "--no-merges", f"{merge_base}..{base_ref}")
    base_commits = base_text.splitlines() if base_text else ()
    branch_text = _git("rev-list", "--no-merges", f"{merge_base}..{branch_ref}")
    branch_commits = branch_text.splitlines() if branch_text else ()

    cache = patch_cache if patch_cache is not None else {}
    base_patch_digests: set[str] = set()
    for commit in base_commits:
        if commit not in cache:
            cache[commit] = _patch_digest(commit)
        digest = cache[commit]
        if digest is not None:
            base_patch_digests.add(digest)
    equivalent: list[str] = []
    unique: list[str] = []
    unclassified = 0
    for commit in branch_commits:
        if commit not in cache:
            cache[commit] = _patch_digest(commit)
        digest = cache[commit]
        if digest is None:
            unclassified += 1
        elif digest in base_patch_digests:
            equivalent.append(commit)
        else:
            unique.append(commit)

    if merge_commits:
        disposition = "preserve-unresolved-merge-history"
    elif unclassified:
        disposition = "preserve-unresolved-unclassified-commits"
    elif unique:
        disposition = "preserve-unique-patches"
    elif ahead > 0 and not tree_matches_base:
        disposition = "preserve-tree-divergence"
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
        commits_behind=behind,
        associated_issue=associated_issue,
        patch_equivalent_commits=tuple(equivalent),
        unique_commits=tuple(unique),
        merge_commits=merge_commits,
        unclassified_commits=unclassified,
        tree_matches_base=tree_matches_base,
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
    patch_cache: dict[str, str | None] = {}
    return tuple(
        audit_branch(base_ref, branch, patch_cache) for branch in sorted(set(branch_refs))
    )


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
