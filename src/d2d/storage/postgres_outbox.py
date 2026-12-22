"""Fenced PostgreSQL outbox publication for immutable archive artifacts."""

from __future__ import annotations

import contextlib
import hashlib
import os
import stat
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from d2d.core.journal_archive import publish_immutable_artifact
from d2d.storage.postgres import FencingToken, PostgresFencedStore, StaleOwnerError


class ArtifactFileConflictError(RuntimeError):
    """Raised when an immutable artifact key already contains different bytes."""


class ArtifactPublicationError(RuntimeError):
    """Raised when an artifact is pending reconciliation or permanently rejected."""


@dataclass(frozen=True, slots=True)
class OutboxReconciliationReport:
    published_event_ids: tuple[str, ...]
    failed_event_ids: tuple[str, ...]
    superseded_event_ids: tuple[str, ...]
    pending_event_ids: tuple[str, ...]
    corrupt_published_event_ids: tuple[str, ...]
    orphan_staged_keys: tuple[str, ...]
    orphan_published_keys: tuple[str, ...]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_component(value: str, *, label: str) -> None:
    if (
        not value
        or len(value) > 128
        or value in {".", ".."}
        or any(
            character not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"
            for character in value
        )
    ):
        raise ValueError(f"{label} is invalid")


def _validate_artifact_key(value: str) -> None:
    if (
        not value
        or len(value) > 512
        or value.startswith("/")
        or "\\" in value
        or "\x00" in value
        or any(part in {"", ".", ".."} for part in value.split("/"))
    ):
        raise ValueError("artifact_key must be a safe relative POSIX path")


def _ensure_directory(path: Path) -> None:
    if path.exists():
        if path.is_symlink() or not path.is_dir():
            raise ValueError("artifact storage directory is unsafe")
        if stat.S_IMODE(path.stat().st_mode) & 0o077:
            raise ValueError("artifact storage directory must be owner-private")
        return
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink() or not path.is_dir():
        raise ValueError("artifact storage directory is unsafe")
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise ValueError("artifact storage directory must be owner-private")


def _reject_symlink_components(base: Path, target: Path) -> None:
    try:
        relative = target.relative_to(base)
    except ValueError as exc:
        raise ValueError("artifact path escapes its configured root") from exc
    current = base
    for component in relative.parts:
        current = current / component
        if current.is_symlink():
            raise ValueError("artifact path contains a symlink component")


class FilesystemArtifactStore:
    """Owner-private staging and no-overwrite publication for immutable artifacts."""

    def __init__(self, root: str | Path) -> None:
        supplied_root = Path(root)
        if supplied_root.exists() and supplied_root.is_symlink():
            raise ValueError("artifact storage root must not be a symlink")
        supplied_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if supplied_root.is_symlink() or not supplied_root.is_dir():
            raise ValueError("artifact storage root must be a regular directory")
        self.root = supplied_root.resolve()
        _ensure_directory(self.root)
        self.staging_root = self.root / ".staging"
        _ensure_directory(self.staging_root)

    def _tenant_root(self, tenant_id: str) -> Path:
        _validate_component(tenant_id, label="tenant_id")
        path = self.root / tenant_id
        _ensure_directory(path)
        return path

    def tenant_root(self, tenant_id: str) -> Path:
        """Return the validated tenant artifact directory."""
        return self._tenant_root(tenant_id)

    def _staged_path(self, tenant_id: str, event_id: str, artifact_key: str) -> Path:
        _validate_component(event_id, label="event_id")
        _validate_artifact_key(artifact_key)
        _validate_component(tenant_id, label="tenant_id")
        tenant_staging = self.staging_root / tenant_id
        _ensure_directory(tenant_staging)
        event_staging = tenant_staging / event_id
        _ensure_directory(event_staging)
        path = event_staging.joinpath(*artifact_key.split("/"))
        resolved = path.resolve(strict=False)
        if not resolved.is_relative_to(event_staging.resolve()):
            raise ValueError("staged artifact path escapes its event directory")
        _reject_symlink_components(event_staging, path)
        current = event_staging
        for component in artifact_key.split("/")[:-1]:
            current = current / component
            _ensure_directory(current)
        return path

    def _published_path(self, tenant_id: str, artifact_key: str) -> Path:
        _validate_artifact_key(artifact_key)
        tenant_root = self._tenant_root(tenant_id)
        path = tenant_root.joinpath(*artifact_key.split("/"))
        resolved = path.resolve(strict=False)
        if not resolved.is_relative_to(tenant_root.resolve()):
            raise ValueError("published artifact path escapes its tenant directory")
        _reject_symlink_components(tenant_root, path)
        current = tenant_root
        for component in artifact_key.split("/")[:-1]:
            current = current / component
            _ensure_directory(current)
        return path

    def artifact_key_for_target(self, tenant_id: str, target_path: str | Path) -> str:
        tenant_root = self._tenant_root(tenant_id)
        supplied_target = Path(target_path)
        if supplied_target.is_symlink():
            raise ValueError("artifact destination must not be a symlink")
        absolute_target = supplied_target.absolute()
        _reject_symlink_components(tenant_root, absolute_target)
        resolved_target = supplied_target.resolve(strict=False)
        try:
            artifact_key = resolved_target.relative_to(tenant_root.resolve()).as_posix()
        except ValueError as exc:
            raise ValueError("artifact destination must be inside the tenant artifact root") from exc
        _validate_artifact_key(artifact_key)
        current = tenant_root
        for component in artifact_key.split("/")[:-1]:
            current = current / component
            _ensure_directory(current)
        return artifact_key

    def stage(
        self,
        tenant_id: str,
        event_id: str,
        artifact_key: str,
        source_path: str | Path,
        *,
        expected_sha256: str,
    ) -> Path:
        source = Path(source_path)
        if source.is_symlink() or not source.is_file():
            raise ValueError("artifact source must be an existing regular file")
        if _sha256_file(source) != expected_sha256:
            raise ValueError("artifact source digest mismatch")
        target = self._staged_path(tenant_id, event_id, artifact_key)
        if target.exists() or target.is_symlink():
            if target.is_symlink() or not target.is_file():
                raise ArtifactFileConflictError("staged artifact path is not a regular file")
            if _sha256_file(target) != expected_sha256:
                raise ArtifactFileConflictError("staged artifact key contains different bytes")
            return target

        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".stage-tmp", dir=target.parent
        )
        temporary = Path(temporary_name)
        digest = hashlib.sha256()
        try:
            with os.fdopen(descriptor, "wb") as writer, source.open("rb") as reader:
                while chunk := reader.read(1024 * 1024):
                    digest.update(chunk)
                    writer.write(chunk)
                writer.flush()
                os.fsync(writer.fileno())
            if digest.hexdigest() != expected_sha256:
                raise ValueError("artifact changed while being staged")
            publish_immutable_artifact(
                temporary, target, expected_sha256=expected_sha256
            )
        finally:
            temporary.unlink(missing_ok=True)
        return target

    def stage_bytes(
        self,
        tenant_id: str,
        event_id: str,
        artifact_key: str,
        content: bytes,
        *,
        expected_sha256: str,
    ) -> Path:
        """Stage immutable bytes with digest and no-overwrite guarantees."""
        if hashlib.sha256(content).hexdigest() != expected_sha256:
            raise ValueError("artifact content digest mismatch")
        target = self._staged_path(tenant_id, event_id, artifact_key)
        if target.exists() or target.is_symlink():
            if target.is_symlink() or not target.is_file():
                raise ArtifactFileConflictError("staged artifact path is not a regular file")
            if _sha256_file(target) != expected_sha256:
                raise ArtifactFileConflictError("staged artifact key contains different bytes")
            return target

        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".stage-tmp", dir=target.parent
        )
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "wb") as writer:
                writer.write(content)
                writer.flush()
                os.fsync(writer.fileno())
            publish_immutable_artifact(
                temporary, target, expected_sha256=expected_sha256
            )
        finally:
            temporary.unlink(missing_ok=True)
        return target

    def staged_path(self, tenant_id: str, event_id: str, artifact_key: str) -> Path:
        return self._staged_path(tenant_id, event_id, artifact_key)

    def staged_event_ids(self, tenant_id: str) -> tuple[str, ...]:
        """List staged rotation/event directories without following symlinks."""
        _validate_component(tenant_id, label="tenant_id")
        tenant_staging = self.staging_root / tenant_id
        if tenant_staging.is_symlink():
            raise ArtifactFileConflictError("tenant staging path must not be a symlink")
        if not tenant_staging.exists():
            return ()
        if not tenant_staging.is_dir():
            raise ArtifactFileConflictError("tenant staging path is not a directory")
        event_ids: list[str] = []
        for event_path in tenant_staging.iterdir():
            if event_path.is_symlink() or not event_path.is_dir():
                raise ArtifactFileConflictError("staging event path is not a regular directory")
            _validate_component(event_path.name, label="event_id")
            event_ids.append(event_path.name)
        return tuple(sorted(event_ids))

    def published_path(self, tenant_id: str, artifact_key: str) -> Path:
        return self._published_path(tenant_id, artifact_key)

    def verify_staged(
        self, tenant_id: str, event_id: str, artifact_key: str, expected_sha256: str
    ) -> bool:
        path = self.staged_path(tenant_id, event_id, artifact_key)
        return (
            path.exists()
            and not path.is_symlink()
            and path.is_file()
            and _sha256_file(path) == expected_sha256
        )

    def verify_published(
        self, tenant_id: str, artifact_key: str, expected_sha256: str
    ) -> bool:
        path = self.published_path(tenant_id, artifact_key)
        return (
            path.exists()
            and not path.is_symlink()
            and path.is_file()
            and _sha256_file(path) == expected_sha256
        )

    def publish(
        self,
        tenant_id: str,
        event_id: str,
        artifact_key: str,
        *,
        expected_sha256: str,
    ) -> bool:
        staged = self.staged_path(tenant_id, event_id, artifact_key)
        target = self.published_path(tenant_id, artifact_key)
        if target.exists():
            if target.is_symlink() or not target.is_file():
                raise ArtifactFileConflictError("published artifact path is not a regular file")
            if _sha256_file(target) != expected_sha256:
                raise ArtifactFileConflictError("published artifact key contains different bytes")
            return False
        if not staged.exists():
            raise FileNotFoundError("staged artifact is missing")
        if staged.is_symlink() or not staged.is_file():
            raise ArtifactFileConflictError("staged artifact path is not a regular file")
        if _sha256_file(staged) != expected_sha256:
            raise ValueError("staged artifact digest mismatch")
        try:
            return publish_immutable_artifact(
                staged, target, expected_sha256=expected_sha256
            )
        except FileExistsError as exc:
            raise ArtifactFileConflictError(
                "published artifact key contains different bytes"
            ) from exc

    def cleanup_staged(
        self,
        tenant_id: str,
        event_id: str,
        artifact_key: str,
        *,
        expected_sha256: str,
    ) -> bool:
        """Remove a staged hard-link only after the published copy is verified."""
        staged = self.staged_path(tenant_id, event_id, artifact_key)
        if not staged.exists():
            return False
        if not self.verify_staged(
            tenant_id, event_id, artifact_key, expected_sha256
        ) or not self.verify_published(tenant_id, artifact_key, expected_sha256):
            return False
        staged.unlink()
        directory_fd = os.open(
            staged.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        )
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        return True

    def scan_orphans(
        self,
        tenant_id: str,
        *,
        known_staged_keys: set[str],
        known_artifact_keys: set[str],
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        _validate_component(tenant_id, label="tenant_id")
        orphan_staged: list[str] = []
        tenant_staging = self.staging_root / tenant_id
        if tenant_staging.exists() and not tenant_staging.is_symlink():
            for path in tenant_staging.rglob("*"):
                if path.is_file() or path.is_symlink():
                    staged_key = path.relative_to(tenant_staging).as_posix()
                    if staged_key not in known_staged_keys:
                        orphan_staged.append(f"{tenant_id}/{staged_key}")

        orphan_published: list[str] = []
        tenant_root = self.root / tenant_id
        if tenant_root.exists() and not tenant_root.is_symlink():
            for path in tenant_root.rglob("*"):
                if path.is_symlink():
                    orphan_published.append(path.relative_to(tenant_root).as_posix())
                elif path.is_file():
                    key = path.relative_to(tenant_root).as_posix()
                    if key not in known_artifact_keys:
                        orphan_published.append(key)
        return tuple(sorted(orphan_staged)), tuple(sorted(orphan_published))


class PostgresArtifactOutboxPublisher:
    """Publish archive files only after a fenced PostgreSQL intent is durable."""

    def __init__(
        self,
        store: PostgresFencedStore,
        token_provider: Callable[[], FencingToken],
        artifact_store: FilesystemArtifactStore,
        *,
        tenant_id: str,
    ) -> None:
        _validate_component(tenant_id, label="tenant_id")
        self.store = store
        self.token_provider = token_provider
        self.artifact_store = artifact_store
        self.tenant_id = tenant_id

    def _current_token(self) -> FencingToken:
        token = self.token_provider()
        if token.tenant_id != self.tenant_id:
            raise ValueError("artifact publisher token belongs to another tenant")
        return token

    def validate_target_path(self, target_path: Path) -> str:
        return self.artifact_store.artifact_key_for_target(
            self.tenant_id, target_path
        )

    def publish_artifact(
        self,
        source_path: Path,
        target_path: Path,
        *,
        event_id: str,
        expected_prior_head: str,
    ) -> None:
        token = self._current_token()
        artifact_key = self.validate_target_path(target_path)
        digest = _sha256_file(source_path)
        self.artifact_store.stage(
            self.tenant_id,
            event_id,
            artifact_key,
            source_path,
            expected_sha256=digest,
        )
        self.store.stage_artifact_intent(
            token,
            event_id=event_id,
            expected_prior_head=expected_prior_head,
            artifact_sha256=digest,
            artifact_key=artifact_key,
        )
        self._publish_pending(token, event_id, artifact_key, digest)

    def _publish_pending(
        self,
        token: FencingToken,
        event_id: str,
        artifact_key: str,
        artifact_sha256: str,
    ) -> None:
        try:
            self.artifact_store.publish(
                self.tenant_id,
                event_id,
                artifact_key,
                expected_sha256=artifact_sha256,
            )
        except FileNotFoundError as exc:
            self.store.fail_artifact_intent(
                token, event_id=event_id, error_code="artifact_missing"
            )
            raise ArtifactPublicationError("committed artifact intent has no staged object") from exc
        except ArtifactFileConflictError as exc:
            self.store.fail_artifact_intent(
                token, event_id=event_id, error_code="artifact_path_conflict"
            )
            raise ArtifactPublicationError("immutable artifact path contains conflicting bytes") from exc
        except ValueError as exc:
            self.store.fail_artifact_intent(
                token, event_id=event_id, error_code="artifact_digest_mismatch"
            )
            raise ArtifactPublicationError("staged artifact digest verification failed") from exc
        except OSError as exc:
            self.store.record_artifact_attempt(
                token, event_id=event_id, error_code="artifact_io_error"
            )
            raise ArtifactPublicationError("artifact publication remains pending for reconciliation") from exc

        if not self.artifact_store.verify_published(
            self.tenant_id, artifact_key, artifact_sha256
        ):
            self.store.fail_artifact_intent(
                token, event_id=event_id, error_code="artifact_digest_mismatch"
            )
            raise ArtifactPublicationError("published artifact digest changed before acknowledgement")
        self.store.publish_artifact_head(token, event_id=event_id)
        event = next(
            (
                item
                for item in self.store.list_artifact_outbox(token)
                if item.event_id == event_id
            ),
            None,
        )
        if event is None or event.status != "published":
            if event is not None and event.status == "superseded":
                raise ArtifactPublicationError("artifact intent was superseded by a different archive head")
            if event is not None and event.status == "failed":
                raise ArtifactPublicationError("artifact intent failed and requires operator attention")
            raise ArtifactPublicationError("artifact intent is pending reconciliation")
        with contextlib.suppress(OSError):
            self.artifact_store.cleanup_staged(
                self.tenant_id, event_id, artifact_key,
                expected_sha256=artifact_sha256,
            )

    def reconcile_pending(self) -> OutboxReconciliationReport:
        """Retry durable pending intents and report staged/published objects without intents."""
        token = self._current_token()
        events = self.store.list_artifact_outbox(token)
        published: list[str] = []
        failed: list[str] = []
        superseded: list[str] = []
        pending: list[str] = []

        for event in events:
            if event.status != "pending":
                continue
            if event.authority_epoch != token.authority_epoch:
                self.store.publish_artifact_head(token, event_id=event.event_id)
                superseded.append(event.event_id)
                continue
            if not event.artifact_key:
                self.store.fail_artifact_intent(
                    token, event_id=event.event_id, error_code="artifact_key_missing"
                )
                failed.append(event.event_id)
                continue
            try:
                final_path = self.artifact_store.published_path(
                    self.tenant_id, event.artifact_key
                )
                staged_path = self.artifact_store.staged_path(
                    self.tenant_id, event.event_id, event.artifact_key
                )
                if final_path.exists():
                    if not self.artifact_store.verify_published(
                        self.tenant_id, event.artifact_key, event.artifact_sha256
                    ):
                        self.store.fail_artifact_intent(
                            token,
                            event_id=event.event_id,
                            error_code="artifact_path_conflict",
                        )
                        failed.append(event.event_id)
                        continue
                elif staged_path.exists():
                    if not self.artifact_store.verify_staged(
                        self.tenant_id,
                        event.event_id,
                        event.artifact_key,
                        event.artifact_sha256,
                    ):
                        self.store.fail_artifact_intent(
                            token,
                            event_id=event.event_id,
                            error_code="artifact_digest_mismatch",
                        )
                        failed.append(event.event_id)
                        continue
                    self.artifact_store.publish(
                        self.tenant_id,
                        event.event_id,
                        event.artifact_key,
                        expected_sha256=event.artifact_sha256,
                    )
                else:
                    self.store.fail_artifact_intent(
                        token, event_id=event.event_id, error_code="artifact_missing"
                    )
                    failed.append(event.event_id)
                    continue

                if not self.artifact_store.verify_published(
                    self.tenant_id, event.artifact_key, event.artifact_sha256
                ):
                    self.store.fail_artifact_intent(
                        token,
                        event_id=event.event_id,
                        error_code="artifact_digest_mismatch",
                    )
                    failed.append(event.event_id)
                    continue
                self.store.publish_artifact_head(token, event_id=event.event_id)
                refreshed = next(
                    (
                        item
                        for item in self.store.list_artifact_outbox(token)
                        if item.event_id == event.event_id
                    ),
                    None,
                )
                if refreshed is not None and refreshed.status == "published":
                    published.append(event.event_id)
                elif refreshed is not None and refreshed.status == "superseded":
                    superseded.append(event.event_id)
                elif refreshed is not None and refreshed.status == "failed":
                    failed.append(event.event_id)
                else:
                    pending.append(event.event_id)
            except StaleOwnerError:
                raise
            except ArtifactFileConflictError:
                self.store.fail_artifact_intent(
                    token, event_id=event.event_id, error_code="artifact_path_conflict"
                )
                failed.append(event.event_id)
            except ValueError:
                self.store.fail_artifact_intent(
                    token, event_id=event.event_id, error_code="artifact_digest_mismatch"
                )
                failed.append(event.event_id)
            except OSError:
                self.store.record_artifact_attempt(
                    token, event_id=event.event_id, error_code="artifact_io_error"
                )
                pending.append(event.event_id)

        refreshed_events = self.store.list_artifact_outbox(token)
        corrupt_published: list[str] = []
        for event in refreshed_events:
            if event.status == "published" and event.artifact_key:
                if not self.artifact_store.verify_published(
                    self.tenant_id, event.artifact_key, event.artifact_sha256
                ):
                    corrupt_published.append(event.event_id)
                    continue
                with contextlib.suppress(OSError):
                    self.artifact_store.cleanup_staged(
                        self.tenant_id,
                        event.event_id,
                        event.artifact_key,
                        expected_sha256=event.artifact_sha256,
                    )
        known_artifact_keys = {
            event.artifact_key for event in refreshed_events
            if event.status in {"pending", "published"}
        }
        known_staged_keys = {
            f"{event.event_id}/{event.artifact_key}" for event in refreshed_events
            if event.status == "pending"
        }
        orphan_staged, orphan_published = self.artifact_store.scan_orphans(
            self.tenant_id,
            known_staged_keys=known_staged_keys,
            known_artifact_keys=known_artifact_keys,
        )
        pending.extend(
            event.event_id for event in refreshed_events
            if event.status == "pending" and event.event_id not in pending
        )
        failed.extend(
            event.event_id for event in refreshed_events
            if event.status == "failed" and event.event_id not in failed
        )
        superseded.extend(
            event.event_id for event in refreshed_events
            if event.status == "superseded" and event.event_id not in superseded
        )
        published.extend(
            event.event_id for event in refreshed_events
            if event.status == "published" and event.event_id not in published
        )
        return OutboxReconciliationReport(
            published_event_ids=tuple(sorted(set(published))),
            failed_event_ids=tuple(sorted(set(failed))),
            superseded_event_ids=tuple(sorted(set(superseded))),
            pending_event_ids=tuple(sorted(set(pending))),
            corrupt_published_event_ids=tuple(sorted(set(corrupt_published))),
            orphan_staged_keys=orphan_staged,
            orphan_published_keys=orphan_published,
        )
