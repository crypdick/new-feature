"""Preview and perform guarded feature teardown."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from new_feature.allocator import feature_environment
from new_feature.commands import run_commands
from new_feature.config import ProjectConfig, load_project_config
from new_feature.control_checkout import require_managed_worktree, unmanaged_worktrees
from new_feature.errors import NewFeatureError
from new_feature.feature_state import IntegrationState, inspect_integration
from new_feature.git import remove_worktree_and_branch, worktree_inventory, worktree_is_clean
from new_feature.inspection import warn_if_config_changed
from new_feature.manifest import (
    FeatureRecord,
    feature_operation_lock,
    load_manifest,
    manifest_lock,
    save_manifest,
)
from new_feature.processes import require_no_worktree_processes
from new_feature.slug import feature_key, slugify
from new_feature.untracked import require_local_files_preserved


@dataclass(frozen=True)
class TeardownTarget:
    """Resolve resources to remove and cleanup environment available for them."""

    worktree: Path
    branch: str | None
    target_branch: str
    record: FeatureRecord | None
    owns_branch: bool

    @property
    def lock_slug(self) -> str:
        if self.record is not None:
            return self.record.slug
        return f"unmanaged-{sha256(os.fsencode(self.worktree)).hexdigest()}"


@dataclass(frozen=True)
class TeardownPreview:
    """Describe cleanup and preflight refusals without changing resources."""

    target: TeardownTarget
    config: ProjectConfig
    refusals: list[str]


def preview_teardown(root: Path, name: str, *, force: bool = False) -> TeardownPreview:
    """Inspect teardown without locks, cleanup, or resource reservations."""
    # NOTE: README.md documents lock-free preview, refusal exits, and cleanup uncertainty.
    config = load_project_config(root)
    target = _resolve_target(root, name, config)
    return TeardownPreview(target, config, [] if force else _refusals(root, target, config))


def teardown_command(root: Path, name: str, *, force: bool, dry_run: bool) -> int:
    """Resolve a CLI selector and serialize removal of its selected worktree."""
    if dry_run:
        preview = preview_teardown(root, name, force=force)
        _preview(preview.target, preview.config, preview.refusals, force=force)
        return 1 if preview.refusals else 0
    config = load_project_config(root)
    target = _resolve_target(root, name, config)
    with feature_operation_lock(root, target.lock_slug):
        if _resolve_target(root, name, config) != target:
            raise NewFeatureError("teardown target changed; check new-feature list and retry")
        return _remove(root, target, config, force=force)


def teardown(root: Path, name: str, *, force: bool) -> int:
    """Remove a feature while its caller holds the feature operation lock."""
    config = load_project_config(root)
    return _remove(root, _resolve_target(root, name, config), config, force=force)


def _remove(root: Path, target: TeardownTarget, config: ProjectConfig, *, force: bool) -> int:
    if not force and (refusals := _refusals(root, target, config)):
        raise NewFeatureError("; ".join(refusals))
    if target.record is None or target.record.status == "inert":
        sys.stderr.write("new-feature: unmanaged or inert worktree; skipping configured teardown commands\n")
    else:
        warn_if_config_changed(config, target.record)
        run_commands(config.teardown, cwd=target.worktree, env=feature_environment(root, target.record))
    require_managed_worktree(root, target.worktree, target.branch)
    if target.record is None:
        _require_no_dependents(root, target.worktree)
    if not force:
        # Cleanup can commit or switch branches, not merely dirty files.
        refusals = _refusals(root, target, config)
        if refusals:
            raise NewFeatureError("; ".join(refusals))
    if Path.cwd().is_relative_to(target.worktree.resolve()):
        os.chdir(root)
    remove_worktree_and_branch(
        root,
        branch=target.branch if target.owns_branch else None,
        worktree=target.worktree,
        # Git refuses ordinary untracked files even after their copies are verified.
        # NOTE: README.md documents safe deletion of preserved local files and excluded artifacts.
        force=True,
        # Integration was checked against our target, not Git's potentially stale upstream.
        force_branch=True,
    )
    if target.record is not None:
        with manifest_lock(root):
            manifest = load_manifest(root)
            del manifest.features[feature_key(target.record.slug)]
            save_manifest(root, manifest)
    return 0


def _resolve_target(root: Path, name: str, config: ProjectConfig) -> TeardownTarget:
    manifest = load_manifest(root)
    slug = _selector_slug(name)
    record = manifest.features.get(feature_key(slug)) if slug is not None else None
    if record is None:
        unmanaged = unmanaged_worktrees(root, manifest)
        worktree = _select_unmanaged(root, name, slug, unmanaged)
        branch = unmanaged[worktree]
        require_managed_worktree(root, worktree, branch)
        _require_no_dependents(root, worktree)
        # Keep legacy branch deletion under .worktrees/, not for arbitrary Git checkouts.
        owns_branch = worktree.parent == root / ".worktrees" and branch != config.target_branch
        return TeardownTarget(worktree, branch, config.target_branch, None, owns_branch)

    worktree = root / record.worktree
    if not worktree.is_dir():
        raise NewFeatureError(
            "feature worktree is missing; run `new-feature doctor --repair` to recover an integrated branch"
        )
    require_managed_worktree(root, worktree, record.branch)
    return TeardownTarget(worktree, record.branch, record.target_branch, record, record.owns_branch)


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


def _require_no_dependents(root: Path, worktree: Path) -> None:
    if load_manifest(worktree).features or any(
        path != worktree and path.is_relative_to(worktree) for path in worktree_inventory(root)
    ):
        raise NewFeatureError(
            f"cannot remove a worktree with its own features or linked worktrees: {worktree}"
        )


def _refusals(root: Path, target: TeardownTarget, config: ProjectConfig) -> list[str]:
    refusals: list[str] = []
    if not worktree_is_clean(
        target.worktree,
        allow_untracked=True,
        inert=target.record is not None and target.record.status == "inert",
    ):
        refusals.append("feature worktree has uncommitted tracked changes; pass --force to abandon them")
    if target.branch is None:
        refusals.append("unmanaged worktree is detached; pass --force to abandon it")
    elif (
        inspect_integration(root, branch=target.branch, target_branch=target.target_branch)
        is IntegrationState.UNMERGED
    ):
        refusals.append("feature branch has unmerged commits; pass --force to abandon them")
    try:
        require_local_files_preserved(root, target.worktree, config.safe_to_delete)
    except NewFeatureError as exc:
        refusals.append(str(exc))
    try:
        require_no_worktree_processes(target.worktree)
    except NewFeatureError as exc:
        refusals.append(str(exc))
    return refusals


def _preview(target: TeardownTarget, config: ProjectConfig, refusals: list[str], *, force: bool) -> None:
    lines = [
        f"Worktree: {target.worktree.resolve()}",
        f"Branch: {target.branch or '(detached)'}",
        f"Target: {target.target_branch}",
        f"Force: {str(force).lower()}",
    ]
    if target.record is None or target.record.status == "inert":
        lines.append("Cleanup: skip configured cleanup (unmanaged or inert worktree)")
    elif config.teardown:
        lines.extend(f"Cleanup: {command}" for command in config.teardown)
        lines.append("Cleanup failure would stop removal even with --force.")
    else:
        lines.append("Cleanup: no configured commands")
    lines.append("Action: remove worktree")
    if target.branch is not None:
        action = "delete" if target.owns_branch else "retain"
        lines.append(f"Action: {action} branch {target.branch}")
    if target.record is not None:
        lines.append(f"Action: remove manifest entry {feature_key(target.record.slug)}")
    lines.extend(f"Refused: {reason}" for reason in refusals)
    if not refusals:
        lines.append("Ready: preflight passed; preview reserves nothing.")
    sys.stdout.write("\n".join(lines) + "\n")
