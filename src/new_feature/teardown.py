"""Preview and perform guarded feature teardown."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from new_feature.allocator import feature_environment
from new_feature.commands import run_commands
from new_feature.config import ProjectConfig, load_project_config
from new_feature.control_checkout import require_managed_worktree
from new_feature.errors import NewFeatureError
from new_feature.feature_state import IntegrationState, inspect_integration
from new_feature.git import remove_worktree_and_branch, worktree_inventory, worktree_is_clean
from new_feature.inspection import warn_if_config_changed
from new_feature.manifest import load_manifest, manifest_lock, save_manifest
from new_feature.processes import require_no_worktree_processes
from new_feature.slug import feature_key
from new_feature.untracked import require_local_files_preserved
from new_feature.worktree_target import WorktreeTarget, lock_worktree, resolve_worktree


@dataclass(frozen=True)
class TeardownPreview:
    """Describe cleanup and preflight refusals without changing resources."""

    target: WorktreeTarget
    config: ProjectConfig
    refusals: list[str]


def preview_teardown(root: Path, name: str, *, force: bool = False) -> TeardownPreview:
    """Inspect teardown without locks, cleanup, or resource reservations."""
    # NOTE: README.md documents lock-free preview, refusal exits, and cleanup uncertainty.
    config = load_project_config(root)
    target = resolve_worktree(root, name, config)
    _require_teardown_target(root, target)
    return TeardownPreview(target, config, [] if force else _refusals(root, target, config))


def teardown_command(root: Path, name: str, *, force: bool, dry_run: bool) -> int:
    """Resolve a CLI selector and serialize removal of its selected worktree."""
    if dry_run:
        preview = preview_teardown(root, name, force=force)
        _preview(preview.target, preview.config, preview.refusals, force=force)
        return 1 if preview.refusals else 0
    config = load_project_config(root)
    with lock_worktree(root, name, config) as target:
        return teardown_target(root, target, config, force=force)


def teardown(root: Path, name: str, *, force: bool) -> int:
    """Remove a feature while its caller holds the feature operation lock."""
    config = load_project_config(root)
    return teardown_target(root, resolve_worktree(root, name, config), config, force=force)


def teardown_target(root: Path, target: WorktreeTarget, config: ProjectConfig, *, force: bool) -> int:
    """Remove the same locked checkout selected by merge or teardown."""
    _require_teardown_target(root, target)
    if not force and (refusals := _refusals(root, target, config)):
        raise NewFeatureError("; ".join(refusals))
    if target.record is None or target.record.status == "inert":
        sys.stderr.write("new-feature: unmanaged or inert worktree; skipping configured teardown commands\n")
    else:
        warn_if_config_changed(config, target.record)
        run_commands(config.teardown, cwd=target.worktree, env=feature_environment(root, target.record))
    _require_teardown_target(root, target)
    if not force:
        # Cleanup can commit or switch branches, not merely dirty files.
        refusals = _refusals(root, target, config)
        if refusals:
            raise NewFeatureError("; ".join(refusals))
    if Path.cwd().is_relative_to(target.worktree.resolve()):
        os.chdir(root)
    remove_worktree_and_branch(
        root,
        branch=target.branch if _owns_branch(target) else None,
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


def _require_teardown_target(root: Path, target: WorktreeTarget) -> None:
    if target.record is not None and not target.worktree.is_dir():
        raise NewFeatureError(
            "feature worktree is missing; run `new-feature doctor --repair` to recover an integrated branch"
        )
    require_managed_worktree(root, target.worktree, target.branch)
    if target.record is None:
        _require_no_dependents(root, target.worktree)


def _owns_branch(target: WorktreeTarget) -> bool:
    if target.record is not None:
        return target.record.owns_branch
    return target.branch != target.target_branch


def _require_no_dependents(root: Path, worktree: Path) -> None:
    if load_manifest(worktree).features or any(
        path != worktree and path.is_relative_to(worktree) for path in worktree_inventory(root)
    ):
        raise NewFeatureError(
            f"cannot remove a worktree with its own features or linked worktrees: {worktree}"
        )


def _refusals(root: Path, target: WorktreeTarget, config: ProjectConfig) -> list[str]:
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


def _preview(target: WorktreeTarget, config: ProjectConfig, refusals: list[str], *, force: bool) -> None:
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
        action = "delete" if _owns_branch(target) else "retain"
        lines.append(f"Action: {action} branch {target.branch}")
    if target.record is not None:
        lines.append(f"Action: remove manifest entry {feature_key(target.record.slug)}")
    lines.extend(f"Refused: {reason}" for reason in refusals)
    if not refusals:
        lines.append("Ready: preflight passed; preview reserves nothing.")
    sys.stdout.write("\n".join(lines) + "\n")
