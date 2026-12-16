from __future__ import annotations

import hmac
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from d2d.core.archive_copy_verification import (
    COPY_VERIFIER_VERSION,
    discover_archive_inventory,
    load_archive_copy_entries,
    verify_anchor_aware_archive_copies,
    verify_surviving_archive_copies,
)
from d2d.core.archive_signatures import ArchiveTrustStore, Ed25519KeyProvider
from d2d.core.decision_trace_store import SCHEMA_VERSION as TRACE_SCHEMA_VERSION
from d2d.core.evidence_store import SCHEMA_VERSION as EVIDENCE_SCHEMA_VERSION
from d2d.core.retention_anchors import (
    RetentionAnchor,
    RetentionAnchorHead,
    RetentionAnchorHeadGuard,
    load_current_retention_anchor,
    publish_retention_anchor,
    retention_anchor_filename,
    sign_retention_anchor,
    verify_retention_anchor,
)
from d2d.core.retention_audit import (
    RetentionAnchorIdentity,
    RetentionDeletionIntent,
    RetentionDeletionJournal,
    RetentionSegmentRef,
)
from d2d.core.retention_executor import RetentionDeletionExecutor, RetentionDeletionResult
from d2d.core.retention_identity import (
    local_machine_actor_id,
    policy_authorized_audit_identifiers,
)
from d2d.core.retention_policy import (
    RetentionCandidate,
    RetentionCopyEvidence,
    RetentionPolicy,
    prepare_retention_deletion_intent,
    retention_candidate_plan_sha256,
)
from d2d.core.retention_runtime import (
    RetentionRuntimeReview,
    build_next_retention_anchor,
    review_oldest_retention_candidate,
)


class RetentionExecutionBlocked(RuntimeError):
    """A stable, fail-closed reason that prevents a retention mutation."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        blockers: tuple[str, ...] = (),
    ) -> None:
        self.code = code
        self.blockers = blockers
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True, slots=True)
class RetentionExecutionPlan:
    review: RetentionRuntimeReview
    current_anchor: RetentionAnchor
    next_anchor: RetentionAnchor
    current_identity: RetentionAnchorIdentity
    next_identity: RetentionAnchorIdentity
    plan_expires_at_utc: str
    plan_sha256: str


class LocalRetentionExecutionCoordinator:
    """Connect the verified review, signed anchor, durable intent, and executor.

    The coordinator is local/self-hosted. Its file-backed head guard provides
    durable compare-and-swap and restart safety, not privileged-host anti-rollback.
    """

    def __init__(
        self,
        *,
        policy: RetentionPolicy,
        copy_registry_path: str | Path,
        copy_evidence_directory: str | Path,
        trust_directory: str | Path,
        trust_store: ArchiveTrustStore,
        provider: Ed25519KeyProvider,
        head_guard: RetentionAnchorHeadGuard,
        journal: RetentionDeletionJournal,
        signing_key_id: str,
    ) -> None:
        self.policy = policy
        self.copy_registry_path = Path(copy_registry_path)
        self.copy_evidence_directory = Path(copy_evidence_directory)
        self.trust_directory = Path(trust_directory)
        self.trust_store = trust_store
        self.provider = provider
        self.head_guard = head_guard
        self.journal = journal
        self.signing_key_id = signing_key_id

    def preview(
        self,
        *,
        plan_expires_at_utc: str,
        now_utc: Any,
    ) -> RetentionExecutionPlan:
        self._verify_journal()
        if self.journal.pending_intents():
            raise RetentionExecutionBlocked(
                "pending_intent_recovery_required",
                "resume the durable pending intent before previewing another deletion",
            )
        head = self.head_guard.read_head()
        if head is None:
            raise RetentionExecutionBlocked(
                "retention_anchor_head_missing",
                "a verified current retention anchor is required",
            )
        current_anchor = load_current_retention_anchor(
            trust_directory=self.trust_directory,
            head_guard=self.head_guard,
            trust_store=self.trust_store,
            provider=self.provider,
        )
        if current_anchor is None:
            raise RetentionExecutionBlocked(
                "retention_anchor_unavailable",
                "the configured head does not select a readable anchor",
            )
        current_identity = _anchor_identity(current_anchor)
        if head != RetentionAnchorHead(current_identity.generation, current_identity.sha256):
            raise RetentionExecutionBlocked(
                "retention_anchor_head_mismatch",
                "the loaded anchor does not match the independently protected head",
            )
        current_anchor_path = self.trust_directory / retention_anchor_filename(head)
        review = review_oldest_retention_candidate(
            self.policy,
            copy_registry_path=self.copy_registry_path,
            copy_evidence_directory=self.copy_evidence_directory,
            current_anchor_path=current_anchor_path,
            trust_store=self.trust_store,
            provider=self.provider,
            now_utc=now_utc,
        )
        if review.blockers:
            raise RetentionExecutionBlocked(
                "retention_review_blocked",
                "the verified review contains blockers",
                blockers=review.blockers,
            )
        if review.candidate is None or review.assessment is None:
            raise RetentionExecutionBlocked(
                "no_eligible_retention_candidate",
                "the review did not produce a complete candidate and assessment",
            )
        if review.current_anchor != current_identity:
            raise RetentionExecutionBlocked(
                "retention_review_anchor_mismatch",
                "the review was not derived from the current head-selected anchor",
            )
        if not review.candidate.surviving_copies:
            raise RetentionExecutionBlocked(
                "surviving_copy_evidence_missing",
                "the candidate has no independently verified surviving-copy evidence",
            )
        verified_at = review.candidate.surviving_copies[0].verified_at_utc
        if any(copy.verified_at_utc != verified_at for copy in review.candidate.surviving_copies):
            raise RetentionExecutionBlocked(
                "surviving_copy_evidence_timestamp_mismatch",
                "all copies in one candidate plan must share the exact verification timestamp",
            )
        next_anchor = build_next_retention_anchor(
            review,
            current_anchor,
            verified_at_utc=verified_at,
            verifier_version=COPY_VERIFIER_VERSION,
        )
        next_identity = _anchor_identity(next_anchor)
        plan_sha256 = retention_candidate_plan_sha256(
            self.policy,
            review.candidate,
            review.segments,
            plan_expires_at_utc,
            current_anchor=current_identity,
            next_anchor=next_identity,
        )
        return RetentionExecutionPlan(
            review=review,
            current_anchor=current_anchor,
            next_anchor=next_anchor,
            current_identity=current_identity,
            next_identity=next_identity,
            plan_expires_at_utc=plan_expires_at_utc,
            plan_sha256=plan_sha256,
        )

    def execute(
        self,
        plan: RetentionExecutionPlan,
        *,
        deletion_id: str,
        actor: str,
        approval_reference: str,
        approved_plan_sha256: str,
        requested_at_utc: str,
        now_utc: Any,
    ) -> RetentionDeletionResult:
        self._verify_journal()
        if self.journal.pending_intents():
            raise RetentionExecutionBlocked(
                "pending_intent_recovery_required",
                "resume the existing durable intent before starting another deletion",
            )
        if plan.review.candidate is None or plan.review.assessment is None:
            raise RetentionExecutionBlocked(
                "retention_plan_incomplete",
                "the approved plan no longer contains a complete candidate assessment",
            )
        if not self.policy.automatic_deletion_enabled or not plan.review.assessment.deletion_permitted:
            raise RetentionExecutionBlocked(
                "automatic_deletion_disabled",
                "automatic retention deletion is disabled by the active policy",
            )
        if self.policy.approval_mode == "policy_authorized":
            trusted_actor = self.policy.trusted_machine_actor_id
            actual_actor = local_machine_actor_id()
            if (
                trusted_actor is None
                or not hmac.compare_digest(actual_actor, trusted_actor)
                or not hmac.compare_digest(actor, actual_actor)
            ):
                raise RetentionExecutionBlocked(
                    "trusted_machine_actor_mismatch",
                    "policy-authorized execution requires the configured local OS actor",
                )
            expected_deletion_id, expected_approval_reference = (
                policy_authorized_audit_identifiers(
                    self.policy.policy_id,
                    self.policy.revision,
                    self.policy.sha256,
                    plan.plan_sha256,
                )
            )
            if (
                deletion_id != expected_deletion_id
                or not hmac.compare_digest(
                    approval_reference, expected_approval_reference
                )
            ):
                raise RetentionExecutionBlocked(
                    "policy_authorized_audit_binding_mismatch",
                    "the unattended audit reference must bind the exact policy and plan",
                )
        if approved_plan_sha256 != plan.plan_sha256:
            raise RetentionExecutionBlocked(
                "approved_plan_digest_mismatch",
                "the supplied approval does not bind this exact retention plan",
            )
        recalculated = retention_candidate_plan_sha256(
            self.policy,
            plan.review.candidate,
            plan.review.segments,
            plan.plan_expires_at_utc,
            current_anchor=plan.current_identity,
            next_anchor=plan.next_identity,
        )
        if recalculated != approved_plan_sha256:
            raise RetentionExecutionBlocked(
                "retention_plan_changed",
                "the plan digest changed after preview; a fresh approval is required",
            )
        current_head = self.head_guard.read_head()
        expected_head = RetentionAnchorHead(
            plan.current_identity.generation,
            plan.current_identity.sha256,
        )
        if current_head != expected_head:
            raise RetentionExecutionBlocked(
                "retention_anchor_head_changed",
                "the head moved after preview; do not publish or delete from a stale plan",
            )

        # Validate approval, expiry, candidate, policy, and exact plan before
        # publishing the immutable anchor. This call does not persist the intent.
        prepare_retention_deletion_intent(
            self.policy,
            plan.review.candidate,
            segments=plan.review.segments,
            deletion_id=deletion_id,
            actor=actor,
            approval_reference=approval_reference,
            approved_plan_sha256=approved_plan_sha256,
            plan_expires_at_utc=plan.plan_expires_at_utc,
            requested_at_utc=requested_at_utc,
            current_anchor=plan.current_identity,
            next_anchor=plan.next_identity,
            now_utc=now_utc,
        )

        protected_paths = self._protected_paths()
        envelope = sign_retention_anchor(
            plan.next_anchor,
            key_id=self.signing_key_id,
            trust_store=self.trust_store,
            provider=self.provider,
            now=now_utc,
        )
        anchor_raw = envelope.to_bytes()
        publish_retention_anchor(
            anchor_raw,
            trust_directory=self.trust_directory,
            protected_paths=protected_paths,
            expected_head=expected_head,
            head_guard=self.head_guard,
            trust_store=self.trust_store,
            provider=self.provider,
        )
        read_back = load_current_retention_anchor(
            trust_directory=self.trust_directory,
            head_guard=self.head_guard,
            trust_store=self.trust_store,
            provider=self.provider,
        )
        if read_back is None or _anchor_identity(read_back) != plan.next_identity:
            raise RetentionExecutionBlocked(
                "retention_anchor_readback_mismatch",
                "the published anchor did not read back as the exact approved next identity",
            )
        if retention_candidate_plan_sha256(
            self.policy,
            plan.review.candidate,
            plan.review.segments,
            plan.plan_expires_at_utc,
            current_anchor=plan.current_identity,
            next_anchor=_anchor_identity(read_back),
        ) != approved_plan_sha256:
            raise RetentionExecutionBlocked(
                "reconciliation_required",
                "the anchor was published but the exact approved plan no longer matches; no intent or deletion was created",
            )

        intent = prepare_retention_deletion_intent(
            self.policy,
            plan.review.candidate,
            segments=plan.review.segments,
            deletion_id=deletion_id,
            actor=actor,
            approval_reference=approval_reference,
            approved_plan_sha256=approved_plan_sha256,
            plan_expires_at_utc=plan.plan_expires_at_utc,
            requested_at_utc=requested_at_utc,
            current_anchor=plan.current_identity,
            next_anchor=plan.next_identity,
            now_utc=now_utc,
        )
        if plan.review.primary_archive_root is None:
            raise RetentionExecutionBlocked(
                "primary_archive_unavailable",
                "the verified review has no resolved primary archive root",
            )
        file_map = dict(plan.review.segment_files)
        return self._executor(
            intent=intent,
            candidate=plan.review.candidate,
            archive_root=plan.review.primary_archive_root,
            file_map=file_map,
            anchor_raw=anchor_raw,
            now_utc=now_utc,
        ).execute(self.policy, plan.review.candidate, intent, now_utc=now_utc)

    def resume_pending(
        self,
        *,
        now_utc: Any,
        check_reconciliation: bool = True,
    ) -> tuple[RetentionDeletionResult, ...]:
        if self.policy.approval_mode == "policy_authorized":
            trusted_actor = self.policy.trusted_machine_actor_id
            actual_actor = local_machine_actor_id()
            if trusted_actor is None or not hmac.compare_digest(
                actual_actor, trusted_actor
            ):
                raise RetentionExecutionBlocked(
                    "trusted_machine_actor_mismatch",
                    "pending unattended retention recovery requires the configured local OS actor",
                )
        self._verify_journal()
        pending = self.journal.pending_intents()
        if not pending:
            if check_reconciliation:
                head = self.head_guard.read_head()
                if head is not None:
                    current_path = self.trust_directory / retention_anchor_filename(head)
                    review = review_oldest_retention_candidate(
                        self.policy,
                        copy_registry_path=self.copy_registry_path,
                        copy_evidence_directory=self.copy_evidence_directory,
                        current_anchor_path=current_path,
                        trust_store=self.trust_store,
                        provider=self.provider,
                        now_utc=now_utc,
                    )
                    if "pre_anchor_segments_require_intent_recovery" in review.blockers:
                        raise RetentionExecutionBlocked(
                            "reconciliation_required",
                            "the anchor advanced but no matching durable deletion intent exists",
                            blockers=review.blockers,
                        )
            return ()
        if len(pending) != 1:
            raise RetentionExecutionBlocked(
                "multiple_pending_intents",
                "more than one pending intent exists; reconcile the journal and anchor chain before resuming",
            )
        intent = pending[0]
        if not self.policy.automatic_deletion_enabled:
            raise RetentionExecutionBlocked(
                "automatic_deletion_disabled",
                "the active policy does not permit resuming automatic deletion",
            )
        expires_at = datetime.fromisoformat(intent.plan_expires_at_utc.replace("Z", "+00:00"))
        if expires_at <= now_utc:
            raise RetentionExecutionBlocked(
                "pending_intent_expired",
                "the approved plan expired before deletion completed; a new approval is required",
            )
        if (
            intent.policy_id != self.policy.policy_id
            or intent.policy_revision != self.policy.revision
            or intent.policy_sha256 != self.policy.sha256
        ):
            raise RetentionExecutionBlocked(
                "pending_intent_policy_mismatch",
                "the active policy differs from the durable intent; reapproval is required",
            )
        current_head = self.head_guard.read_head()
        expected_next_head = RetentionAnchorHead(
            intent.next_anchor.generation,
            intent.next_anchor.sha256,
        )
        if current_head != expected_next_head:
            raise RetentionExecutionBlocked(
                "pending_intent_head_mismatch",
                "the protected head does not select the pending intent's next anchor",
            )
        next_anchor = load_current_retention_anchor(
            trust_directory=self.trust_directory,
            head_guard=self.head_guard,
            trust_store=self.trust_store,
            provider=self.provider,
        )
        if next_anchor is None or _anchor_identity(next_anchor) != intent.next_anchor:
            raise RetentionExecutionBlocked(
                "pending_intent_anchor_mismatch",
                "the head-selected anchor does not match the durable intent",
            )
        next_anchor_path = self.trust_directory / retention_anchor_filename(expected_next_head)
        anchor_raw = next_anchor_path.read_bytes()
        previous_anchor = self._load_anchor_identity(intent.current_anchor)
        if (
            previous_anchor.document.get("pair_id") != intent.pair_id
            or next_anchor.document.get("previous_anchor_sha256") != previous_anchor.sha256
            or next_anchor.generation != previous_anchor.generation + 1
        ):
            raise RetentionExecutionBlocked(
                "pending_intent_anchor_chain_mismatch",
                "the pending intent does not match the signed previous/next anchor pair",
            )

        anchor_report = self._anchor_report(intent, anchor_raw, now_utc)
        candidate = self.candidate_from_intent(intent, anchor_report)
        calculated = retention_candidate_plan_sha256(
            self.policy,
            candidate,
            intent.segments,
            intent.plan_expires_at_utc,
            current_anchor=intent.current_anchor,
            next_anchor=intent.next_anchor,
        )
        if calculated != intent.plan_sha256:
            raise RetentionExecutionBlocked(
                "pending_intent_plan_mismatch",
                "the persisted plan snapshot cannot be reconstructed exactly",
            )
        archive_root, file_map = self._resolve_intent_files(intent, now_utc)
        result = self._executor(
            intent=intent,
            candidate=candidate,
            archive_root=archive_root,
            file_map=file_map,
            anchor_raw=anchor_raw,
            now_utc=now_utc,
        ).execute(self.policy, candidate, intent, now_utc=now_utc)
        return (result,)

    def _verify_journal(self) -> None:
        report = self.journal.verify()
        if not report.valid:
            raise RetentionExecutionBlocked(
                "retention_journal_invalid",
                "the durable deletion journal failed integrity verification",
            )

    def _protected_paths(self) -> tuple[Path, ...]:
        copies = load_archive_copy_entries(self.copy_registry_path)
        return (
            *(copy.archive_root for copy in copies),
            self.copy_registry_path.resolve(strict=True),
            self.copy_evidence_directory.resolve(strict=True),
        )

    def _load_anchor_identity(self, identity: RetentionAnchorIdentity) -> RetentionAnchor:
        head = RetentionAnchorHead(identity.generation, identity.sha256)
        path = self.trust_directory / retention_anchor_filename(head)
        if path.is_symlink() or not path.is_file():
            raise RetentionExecutionBlocked(
                "pending_intent_previous_anchor_missing",
                "the immutable previous anchor selected by the intent is unavailable",
            )
        anchor = verify_retention_anchor(
            path.read_bytes(),
            trust_store=self.trust_store,
            provider=self.provider,
        )
        if _anchor_identity(anchor) != identity:
            raise RetentionExecutionBlocked(
                "pending_intent_previous_anchor_mismatch",
                "the immutable previous anchor does not match the intent identity",
            )
        return anchor

    def _anchor_report(
        self,
        intent: RetentionDeletionIntent,
        anchor_raw: bytes,
        now_utc: Any,
    ) -> Any:
        report = verify_anchor_aware_archive_copies(
            self.copy_registry_path,
            self.copy_evidence_directory,
            anchor_raw,
            trust_directory=self.trust_directory,
            trust_store=self.trust_store,
            provider=self.provider,
            now=now_utc,
        )
        if _segment_key(report.previous_anchor_pair_segments) != _segment_key(intent.segments):
            raise RetentionExecutionBlocked(
                "pending_intent_segment_pair_mismatch",
                "the signed previous anchor pair differs from the durable intent segments",
            )
        if report.previous_anchor_pair_created_at_utc is None:
            raise RetentionExecutionBlocked(
                "pending_intent_pair_timestamp_missing",
                "the signed anchor chain has no verified candidate-pair timestamp",
            )
        return report

    def _resolve_intent_files(
        self,
        intent: RetentionDeletionIntent,
        now_utc: Any,
    ) -> tuple[Path, dict[str, tuple[Path, ...]]]:
        survivor_report = verify_surviving_archive_copies(
            self.copy_registry_path,
            self.copy_evidence_directory,
            intent,
            now=now_utc,
        )
        if (
            survivor_report.copies_verified < self.policy.minimum_verified_copies
            or survivor_report.segments_verified < len(intent.segments)
        ):
            raise RetentionExecutionBlocked(
                "pending_intent_survivor_verification_failed",
                "full-history recovery copies did not independently verify the intent segments",
            )
        copies = load_archive_copy_entries(self.copy_registry_path)
        primary_copies = [copy for copy in copies if copy.placement_claim == "primary"]
        if len(primary_copies) != 1:
            raise RetentionExecutionBlocked(
                "primary_archive_ambiguous",
                "the copy registry must identify exactly one primary archive",
            )
        primary = primary_copies[0]
        expected_copy_ids = {copy.copy_id for copy in intent.surviving_copies}
        survivors = [copy for copy in copies if copy.copy_id in expected_copy_ids]
        if (
            {copy.copy_id for copy in survivors} != expected_copy_ids
            or len(survivors) != len(expected_copy_ids)
        ):
            raise RetentionExecutionBlocked(
                "pending_intent_survivor_inventory_changed",
                "the configured recovery-copy inventory differs from the durable intent",
            )

        canonical_layout: dict[tuple[str, str], tuple[Path, str]] | None = None
        for survivor in survivors:
            layout: dict[tuple[str, str], tuple[Path, str]] = {}
            journal_specs: tuple[
                tuple[Literal["evidence"], int],
                tuple[Literal["decision_trace"], int],
            ] = (
                ("evidence", EVIDENCE_SCHEMA_VERSION),
                ("decision_trace", TRACE_SCHEMA_VERSION),
            )
            for kind, schema_version in journal_specs:
                inventory = discover_archive_inventory(
                    survivor.archive_root,
                    journal_kind=kind,
                    schema_version=schema_version,
                )
                for segment in intent.segments:
                    if segment.kind != kind:
                        continue
                    matches = [entry for entry in inventory if entry[2] == segment.segment_id]
                    if len(matches) != 1:
                        raise RetentionExecutionBlocked(
                            "pending_intent_survivor_segment_missing",
                            f"recovery copy {survivor.copy_id} does not contain exactly one {kind} segment {segment.segment_id}",
                        )
                    sequence_start, sequence_end, _segment_id, _database, manifest, document = matches[0]
                    if (
                        document.get("rotation_id") != intent.pair_id
                        or document.get("database_sha256") != segment.sha256
                        or sequence_start != segment.sequence_start
                        or sequence_end != segment.sequence_end
                    ):
                        raise RetentionExecutionBlocked(
                            "pending_intent_survivor_segment_mismatch",
                            f"recovery copy {survivor.copy_id} contains different metadata for {segment.segment_id}",
                        )
                    relative_manifest = manifest.relative_to(survivor.archive_root)
                    database_file = document.get("database_file")
                    if (
                        not isinstance(database_file, str)
                        or not database_file
                        or Path(database_file).name != database_file
                        or "/" in database_file
                        or "\\" in database_file
                    ):
                        raise RetentionExecutionBlocked(
                            "pending_intent_database_path_invalid",
                            f"recovery manifest for {segment.segment_id} has an unsafe database filename",
                        )
                    layout[(kind, segment.segment_id)] = (relative_manifest, database_file)
            if canonical_layout is None:
                canonical_layout = layout
            elif canonical_layout != layout:
                raise RetentionExecutionBlocked(
                    "recovery_copy_layout_mismatch",
                    "recovery copies do not share one deterministic segment path layout",
                )
        if canonical_layout is None or len(canonical_layout) != len(intent.segments):
            raise RetentionExecutionBlocked(
                "pending_intent_segment_layout_incomplete",
                "the recovery-copy manifests do not resolve every intent segment",
            )

        root = primary.archive_root.resolve(strict=True)
        primary_inventories = {
            "evidence": discover_archive_inventory(
                root,
                journal_kind="evidence",
                schema_version=EVIDENCE_SCHEMA_VERSION,
            ),
            "decision_trace": discover_archive_inventory(
                root,
                journal_kind="decision_trace",
                schema_version=TRACE_SCHEMA_VERSION,
            ),
        }
        file_map: dict[str, tuple[Path, ...]] = {}
        for segment in intent.segments:
            relative_manifest, database_file = canonical_layout[(segment.kind, segment.segment_id)]
            if relative_manifest.is_absolute() or ".." in relative_manifest.parts:
                raise RetentionExecutionBlocked(
                    "pending_intent_manifest_path_unsafe",
                    "a recovery-copy manifest path escapes its archive root",
                )
            manifest_path = root / relative_manifest
            database_path = manifest_path.parent / database_file
            _assert_safe_archive_target(root, manifest_path)
            _assert_safe_archive_target(root, database_path)
            primary_matches = [
                entry
                for entry in primary_inventories[segment.kind]
                if entry[2] == segment.segment_id
            ]
            if len(primary_matches) > 1 or (
                primary_matches
                and (
                    primary_matches[0][3] != database_path
                    or primary_matches[0][4] != manifest_path
                )
            ):
                raise RetentionExecutionBlocked(
                    "primary_archive_segment_path_mismatch",
                    f"the primary archive has a duplicate or relocated manifest for {segment.segment_id}",
                )
            database_matches = [
                path
                for path in manifest_path.parent.rglob(database_file)
                if path.is_file() or path.is_symlink()
            ]
            if database_matches and (
                len(database_matches) != 1 or database_matches[0] != database_path
            ):
                raise RetentionExecutionBlocked(
                    "primary_archive_database_path_mismatch",
                    f"the primary archive has an orphaned or relocated database for {segment.segment_id}",
                )
            file_map[segment.segment_id] = (database_path, manifest_path)
        return root, file_map

    def _executor(
        self,
        *,
        intent: RetentionDeletionIntent,
        candidate: RetentionCandidate,
        archive_root: Path,
        file_map: dict[str, tuple[Path, ...]],
        anchor_raw: bytes,
        now_utc: Any,
    ) -> RetentionDeletionExecutor:
        expected_prefix = {
            f"{segment.kind}:{segment.segment_id}" for segment in intent.segments
        }
        target_paths = tuple(
            path
            for segment in intent.segments
            for path in file_map[segment.segment_id]
        )
        retained_prefix_calls = 0

        def verify_deletion_evidence(_intent: RetentionDeletionIntent) -> bool:
            head = self.head_guard.read_head()
            expected_head = RetentionAnchorHead(
                intent.next_anchor.generation,
                intent.next_anchor.sha256,
            )
            if head != expected_head:
                return False
            current = load_current_retention_anchor(
                trust_directory=self.trust_directory,
                head_guard=self.head_guard,
                trust_store=self.trust_store,
                provider=self.provider,
            )
            if current is None or _anchor_identity(current) != intent.next_anchor:
                return False
            report = self._anchor_report(intent, anchor_raw, now_utc)
            observed = set(report.primary_unanchored_prefix_segment_ids)
            if not observed.issubset(expected_prefix):
                return False
            has_intent = self.journal.has_event(intent.deletion_id, "intent")
            return observed == expected_prefix if not has_intent else True

        def verify_surviving_copies(_intent: RetentionDeletionIntent) -> bool:
            report = verify_surviving_archive_copies(
                self.copy_registry_path,
                self.copy_evidence_directory,
                intent,
                now=now_utc,
            )
            return (
                report.copies_verified >= self.policy.minimum_verified_copies
                and report.segments_verified >= len(intent.segments)
            )

        def verify_retained_prefix(_intent: RetentionDeletionIntent) -> bool:
            nonlocal retained_prefix_calls
            report = self._anchor_report(intent, anchor_raw, now_utc)
            observed = set(report.primary_unanchored_prefix_segment_ids)
            if not observed.issubset(expected_prefix):
                return False
            retained_prefix_calls += 1
            if retained_prefix_calls == 1:
                has_intent = self.journal.has_event(intent.deletion_id, "intent")
                return observed == expected_prefix if not has_intent else True
            return not observed and not any(path.exists() for path in target_paths)

        def resolve_segment_files(segment: RetentionSegmentRef) -> tuple[Path, ...]:
            try:
                return file_map[segment.segment_id]
            except KeyError:
                raise ValueError(
                    f"no verified primary archive paths for segment {segment.segment_id}"
                ) from None

        return RetentionDeletionExecutor(
            archive_root=archive_root,
            journal=self.journal,
            resolve_segment_files=resolve_segment_files,
            verify_deletion_evidence=verify_deletion_evidence,
            verify_surviving_copies=verify_surviving_copies,
            verify_retained_prefix=verify_retained_prefix,
        )

    def candidate_from_intent(
        self,
        intent: RetentionDeletionIntent,
        anchor_report: Any,
    ) -> RetentionCandidate:
        copies = tuple(
            RetentionCopyEvidence(
                copy_id=copy.copy_id,
                failure_domain=copy.failure_domain,
                verification_evidence_sha256=copy.verification_sha256,
                verified_at_utc=copy.verified_at_utc,
            )
            for copy in intent.surviving_copies
        )
        created_at = anchor_report.previous_anchor_pair_created_at_utc
        if not isinstance(created_at, str) or not created_at:
            raise RetentionExecutionBlocked(
                "pending_intent_pair_timestamp_missing",
                "the signed anchor chain has no verified candidate-pair timestamp",
            )
        return RetentionCandidate(
            pair_id=intent.pair_id,
            created_at_utc=created_at,
            evidence_segment_ids=tuple(
                segment.segment_id for segment in intent.segments if segment.kind == "evidence"
            ),
            decision_trace_segment_ids=tuple(
                segment.segment_id for segment in intent.segments if segment.kind == "decision_trace"
            ),
            anchor_verified=True,
            dependencies_verified=True,
            legal_hold=intent.pair_id in self.policy.legal_hold_pair_ids,
            surviving_copies=copies,
        )


def _anchor_identity(anchor: RetentionAnchor) -> RetentionAnchorIdentity:
    document = anchor.document
    return RetentionAnchorIdentity(
        anchor_id=anchor.anchor_id,
        generation=anchor.generation,
        sha256=anchor.sha256,
        previous_anchor_sha256=document.get("previous_anchor_sha256"),
        verification_evidence_sha256=document["verification_evidence_sha256"],
    )


def _segment_key(segments: tuple[RetentionSegmentRef, ...]) -> tuple[tuple[str, str, str, int, int], ...]:
    return tuple(
        sorted(
            (
                segment.kind,
                segment.segment_id,
                segment.sha256,
                segment.sequence_start,
                segment.sequence_end,
            )
            for segment in segments
        )
    )


def _assert_safe_archive_target(root: Path, target: Path) -> None:
    if root not in target.parents:
        raise RetentionExecutionBlocked(
            "archive_target_path_escape",
            "a resolved target path escapes the primary archive root",
        )
    current = root
    for part in target.relative_to(root).parts[:-1]:
        current = current / part
        if current.exists() and current.is_symlink():
            raise RetentionExecutionBlocked(
                "archive_target_symlink",
                "a target directory contains a symlink",
            )
    if target.exists() and (target.is_symlink() or not target.is_file()):
        raise RetentionExecutionBlocked(
            "archive_target_not_regular_file",
            "an existing target must be a regular non-symlink file",
        )


__all__ = [
    "LocalRetentionExecutionCoordinator",
    "RetentionExecutionBlocked",
    "RetentionExecutionPlan",
]
