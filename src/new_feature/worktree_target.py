"""Resolve the Git worktree selected for merge or teardown."""

from __future__ import annotations

import os
from collections.abc import Iterator  # noqa: TC003 - beartype needs annotation types at runtime
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path  # noqa: TC003 - beartype needs annotation types at runtime

from new_feature.allocator import feature_environment, feature_identity
from new_feature.config import ProjectConfig  # noqa: TC001 - beartype needs annotation types at runtime
from new_feature.control_checkout import unmanaged_worktrees
from new_feature.errors import NewFeatureError
from new_feature.manifest import FeatureRecord, feature_operation_lock, load_manifest
from new_feature.slug import feature_key, slugify


@dataclass(frozen=True)
class WorktreeTarget:
    """Selected worktree, with its manifest record only if managed."""

    worktree: Path
    branch: str | None
    target_branch: str
    record: FeatureRecord | None

    @property
    def name(self) -> str:
        return self.record.name if self.record is not None else self.worktree.name

    @property
    def lock_slug(self) -> str:
        if self.record is not None:
            return self.record.slug
        return f"unmanaged-{sha256(os.fsencode(self.worktree)).hexdigest()}"

    @property
    def merge_branch(self) -> str:
        if self.branch is None:
            raise NewFeatureError("cannot merge a detached worktree; check out a branch first")
        return self.branch

    def environment(self, root: Path) -> dict[str, str]:
        """Supply hook identity without allocating environment for unmanaged worktrees."""
        if self.record is not None:
            return feature_environment(root, self.record)
        return feature_identity(self.name, self.lock_slug, self.merge_branch, self.worktree, root)


def resolve_worktree(root: Path, name: str, config: ProjectConfig) -> WorktreeTarget:
    """Find a managed feature by name or an unmanaged checkout by name or path."""
    manifest = load_manifest(root)
    slug = _selector_slug(name)
    record = manifest.features.get(feature_key(slug)) if slug is not None else None
    if record is not None:
        return WorktreeTarget(root / record.worktree, record.branch, record.target_branch, record)
    inventory = unmanaged_worktrees(root, manifest)
    worktree = _select_unmanaged(root, name, slug, inventory)
    return WorktreeTarget(worktree, inventory[worktree], config.target_branch, None)


@contextmanager
def lock_worktree(root: Path, name: str, config: ProjectConfig) -> Iterator[WorktreeTarget]:
    """Serialize merge and teardown, including different selectors for the same path."""
    target = resolve_worktree(root, name, config)
    with feature_operation_lock(root, target.lock_slug):
        if resolve_worktree(root, name, config) != target:
            raise NewFeatureError("worktree target changed; check new-feature list and retry")
        yield target


def _select_unmanaged(root: Path, name: str, slug: str | None, inventory: dict[Path, str | None]) -> Path:
    if "/" in name:
        path = (root / name).resolve()
        if path in inventory:
            return path
    else:
        legacy_path = root / ".worktrees" / slug if slug is not None else None
        matches = [path for path in inventory if path.name == name or path == legacy_path]
        if len(matches) == 1:
            return matches[0]
        if matches:
            raise NewFeatureError(f"ambiguous unmanaged worktree: {name}; use its path from new-feature list")
    raise NewFeatureError(f"unknown feature or unmanaged worktree: {name}")


def _selector_slug(name: str) -> str | None:
    if "/" not in name:
        try:
            return slugify(name)
        except NewFeatureError:
            # A Git directory name need not be a valid feature name.
            return None
    return None
