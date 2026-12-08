"""Discover and remove Git worktrees without treating them as managed features."""

from __future__ import annotations

import json
import subprocess
from contextlib import contextmanager

import pytest

from new_feature import worktree_target
from new_feature.cli import main
from tests.conftest import init_git_repo


def git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root, text=True).strip()


def test_list_discovers_linked_worktrees_without_changing_managed_json(tmp_path, monkeypatch, capsys):
    root = tmp_path / "repo"
    root.mkdir()
    init_git_repo(root)
    monkeypatch.chdir(root)
    assert main(["create", "managed", "--no-agent"]) == 0
    local = root / ".worktrees/manual"
    external = tmp_path / "outside with spaces"
    git(root, "worktree", "add", "-b", "manual-branch", str(local))
    git(root, "worktree", "add", "--detach", str(external))
    capsys.readouterr()

    assert main(["list"]) == 0
    output = capsys.readouterr().out
    assert f"manual\tunmanaged\tmanual-branch\t{local}" in output
    assert f"outside with spaces\tunmanaged\t(detached)\t{external}" in output
    assert main(["status", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert [feature["slug"] for feature in report["features"]] == ["managed"]
    assert report["unmanaged_worktrees"] == [
        {"name": external.name, "branch": None, "worktree": str(external)},
        {"name": local.name, "branch": "manual-branch", "worktree": str(local)},
    ]


def test_teardown_external_worktree_by_path_deletes_branch_and_skips_hooks(tmp_path, monkeypatch, capsys):
    root = tmp_path / "repo"
    root.mkdir()
    init_git_repo(root, '[tool.new-feature]\nteardown=["exit 42"]\n')
    worktree = tmp_path / "_"
    git(root, "worktree", "add", "-b", "existing-branch", str(worktree))
    monkeypatch.chdir(root)

    assert main(["teardown", worktree.name, "--dry-run"]) == 0
    assert "Action: delete branch existing-branch" in capsys.readouterr().out
    assert main(["teardown", str(worktree)]) == 0
    assert "skipping configured teardown commands" in capsys.readouterr().err
    assert not worktree.exists()
    assert not git(root, "branch", "--list", "existing-branch")
    assert not (root / ".new-feature/manifest.toml").exists()


def test_teardown_preserves_target_branch_in_an_unmanaged_worktree(tmp_path, monkeypatch, capsys):
    init_git_repo(tmp_path)
    git(tmp_path, "branch", "-m", "primary")
    worktree = tmp_path / "target-checkout"
    git(tmp_path, "worktree", "add", "-b", "main", str(worktree))
    monkeypatch.chdir(tmp_path)
    assert main(["teardown", worktree.name, "--dry-run"]) == 0
    assert "Action: retain branch main" in capsys.readouterr().out
    assert main(["teardown", worktree.name]) == 0
    assert not worktree.exists()
    assert git(tmp_path, "branch", "--list", "main") == "main"


def test_merge_unmanaged_by_path_runs_checks_and_copies_local_files(tmp_path, monkeypatch, capsys):
    root = tmp_path / "repo"
    root.mkdir()
    init_git_repo(
        root,
        """[tool.new-feature]
pre_merge = ['test "$PWD" = "$NEW_FEATURE_WORKTREE" && test "$NEW_FEATURE_BRANCH" = manual && test -z "${UNALLOCATED+x}"']
post_merge = ['test "$PWD" = "$NEW_FEATURE_REPO_ROOT" && test -f committed']
[tool.new-feature.env]
UNALLOCATED = { value = "should not be set" }
""",
    )
    monkeypatch.delenv("UNALLOCATED", raising=False)
    worktree = tmp_path / "outside with spaces"
    git(root, "worktree", "add", "-b", "manual", str(worktree))
    (worktree / "committed").write_text("merge me", encoding="utf-8")
    git(worktree, "add", "committed")
    git(worktree, "commit", "-m", "Manual change")
    (worktree / "draft").write_text("copy me", encoding="utf-8")
    monkeypatch.chdir(root)

    assert main(["merge", "--include-untracked", str(worktree)]) == 0
    assert f"new-feature teardown '{worktree}'" in capsys.readouterr().out
    assert (root / "committed").read_text(encoding="utf-8") == "merge me"
    assert (root / "draft").read_text(encoding="utf-8") == "copy me"
    assert not (root / ".new-feature/manifest.toml").exists()

    assert main(["teardown", worktree.name]) == 0
    assert not worktree.exists()
    assert not git(root, "branch", "--list", "manual")


@pytest.mark.parametrize("already_merged", [False, True])
def test_unmanaged_merge_honors_auto_teardown(tmp_path, monkeypatch, already_merged):
    init_git_repo(tmp_path, '[tool.new-feature]\nauto-teardown = true\nteardown=["exit 42"]\n')
    worktree = tmp_path / "elsewhere/manual"
    git(tmp_path, "worktree", "add", "-b", "manual", str(worktree))
    git(worktree, "commit", "--allow-empty", "-m", "Manual change")
    commit = git(worktree, "rev-parse", "HEAD")
    if already_merged:
        git(tmp_path, "merge", "--ff-only", "manual")
    monkeypatch.chdir(tmp_path)

    assert main(["merge", worktree.name]) == 0
    git(tmp_path, "merge-base", "--is-ancestor", commit, "main")
    assert not worktree.exists()
    assert not git(tmp_path, "branch", "--list", "manual")
    assert not (tmp_path / ".new-feature/manifest.toml").exists()


def test_unmanaged_merge_rolls_back_when_post_merge_check_fails(tmp_path, monkeypatch, capsys):
    init_git_repo(tmp_path, '[tool.new-feature]\nauto-teardown = true\npost_merge=["exit 47"]\n')
    worktree = tmp_path / "elsewhere/manual"
    git(tmp_path, "worktree", "add", "-b", "manual", str(worktree))
    git(worktree, "commit", "--allow-empty", "-m", "Manual change")
    feature = git(worktree, "rev-parse", "HEAD")
    base = git(tmp_path, "rev-parse", "HEAD")
    monkeypatch.chdir(tmp_path)

    assert main(["merge", str(worktree)]) == 1
    assert "exit code 47" in capsys.readouterr().err
    assert git(tmp_path, "rev-parse", "HEAD") == base
    assert not git(tmp_path, "status", "--porcelain", "--untracked-files=no")
    assert worktree.is_dir()
    assert git(tmp_path, "rev-parse", "refs/heads/manual") == feature


def test_nested_unmanaged_merge_preserves_unrelated_dirty_target(tmp_path, monkeypatch, capsys):
    init_git_repo(tmp_path)
    worktree = tmp_path / "elsewhere/manual"
    git(tmp_path, "worktree", "add", "-b", "manual", str(worktree))
    git(worktree, "commit", "--allow-empty", "-m", "Manual change")
    draft = tmp_path / "draft"
    draft.write_text("uncommitted target work", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert main(["merge", worktree.name]) == 1
    assert "--ignore-dirty" in capsys.readouterr().err

    assert main(["merge", "--ignore-dirty", worktree.name]) == 0
    git(tmp_path, "merge-base", "--is-ancestor", "manual", "main")
    assert draft.read_text(encoding="utf-8") == "uncommitted target work"
    assert not git(tmp_path, "stash", "list")
    assert (worktree / ".git").is_file()


def test_merge_refuses_incoming_files_inside_a_linked_worktree(tmp_path, monkeypatch, capsys):
    init_git_repo(tmp_path)
    worktree = tmp_path / "elsewhere/manual"
    git(tmp_path, "worktree", "add", "-b", "manual", str(worktree))
    relative = worktree.relative_to(tmp_path) / "incoming"
    file = worktree / relative
    file.parent.mkdir(parents=True)
    file.write_text("do not write into the linked checkout", encoding="utf-8")
    git(worktree, "add", str(relative))
    git(worktree, "commit", "-m", "Overlap linked worktree")
    base = git(tmp_path, "rev-parse", "HEAD")
    monkeypatch.chdir(tmp_path)
    assert main(["merge", worktree.name]) == 1
    assert "incoming tracked paths overlap a linked worktree" in capsys.readouterr().err
    assert git(tmp_path, "rev-parse", "HEAD") == base
    assert not (tmp_path / relative).exists()


def test_merge_refuses_detached_unmanaged_worktree(tmp_path, monkeypatch, capsys):
    init_git_repo(tmp_path)
    worktree = tmp_path / "elsewhere/detached"
    git(tmp_path, "worktree", "add", "--detach", str(worktree))
    monkeypatch.chdir(tmp_path)
    assert main(["merge", str(worktree)]) == 1
    assert "cannot merge a detached worktree" in capsys.readouterr().err
    assert worktree.is_dir()


def test_ambiguous_names_and_nonworktrees_cannot_be_removed(tmp_path, monkeypatch, capsys):
    init_git_repo(tmp_path)
    worktrees = [tmp_path / ".worktrees/reused", tmp_path / "elsewhere/reused"]
    for index, path in enumerate(worktrees):
        git(tmp_path, "worktree", "add", "-b", f"branch-{index}", str(path))
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.chdir(tmp_path)
    assert main(["teardown", "reused", "--force"]) == 1
    assert "ambiguous unmanaged worktree" in capsys.readouterr().err
    for path in (plain, tmp_path):
        assert main(["teardown", str(path), "--force"]) == 1
        assert path.is_dir()
    assert main(["teardown", "elsewhere/reused"]) == 0
    assert not worktrees[1].exists()
    assert worktrees[0].is_dir()


def test_unmanaged_teardown_keeps_dirty_and_unmerged_work(tmp_path, monkeypatch, capsys):
    init_git_repo(tmp_path)
    worktree = tmp_path / "elsewhere/manual"
    git(tmp_path, "worktree", "add", "-b", "manual", str(worktree))
    readme = worktree / "README.md"
    readme.write_text("committed work", encoding="utf-8")
    git(worktree, "commit", "-am", "Unmerged work")
    readme.write_text("uncommitted work", encoding="utf-8")
    draft = worktree / "draft"
    draft.write_text("not copied", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    assert main(["teardown", str(worktree)]) == 1
    error = capsys.readouterr().err
    assert "uncommitted tracked changes" in error
    assert "unmerged commits" in error
    assert "unpreserved untracked or ignored files" in error
    assert readme.read_text(encoding="utf-8") == "uncommitted work"
    assert draft.is_file()


def test_worktree_owned_by_another_checkout_is_not_unmanaged(tmp_path, monkeypatch, capsys):
    init_git_repo(tmp_path)
    owner = tmp_path / "owner"
    git(tmp_path, "worktree", "add", "-b", "owner", str(owner))
    (owner / "pyproject.toml").write_text('[tool.new-feature]\ntarget_branch="owner"\n', encoding="utf-8")
    git(owner, "add", "pyproject.toml")
    git(owner, "commit", "-am", "Use owner as target")
    monkeypatch.chdir(owner)
    assert main(["create", "owned", "--no-agent"]) == 0
    capsys.readouterr()
    child = owner / ".worktrees/owned"
    monkeypatch.chdir(tmp_path)

    assert main(["list", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert [item["worktree"] for item in report["unmanaged_worktrees"]] == [str(owner)]
    manifest = owner / ".new-feature/manifest.toml"
    manifest.write_text("invalid[", encoding="utf-8")
    assert main(["list", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert [item["worktree"] for item in report["unmanaged_worktrees"]] == [str(owner)]
    assert main(["teardown", str(child), "--force"]) == 1
    assert child.is_dir()


@pytest.mark.parametrize("manifest_owned", [True, False])
def test_teardown_will_not_remove_a_worktree_containing_another(
    tmp_path, monkeypatch, capsys, manifest_owned
):
    init_git_repo(tmp_path)
    owner = tmp_path / "owner"
    git(tmp_path, "worktree", "add", "-b", "owner", str(owner))
    child = owner / "nested"
    if manifest_owned:
        from new_feature.manifest import FeatureRecord, Manifest, save_manifest

        record = FeatureRecord("gone", "gone", "gone", "nested", "owner", "active", "")
        save_manifest(owner, Manifest(features={"gone": record}))
    else:
        git(tmp_path, "worktree", "add", "-b", "nested", str(child))
    monkeypatch.chdir(tmp_path)
    assert main(["teardown", str(owner), "--force"]) == 1
    assert "its own features or linked worktrees" in capsys.readouterr().err
    assert owner.is_dir()


def test_teardown_refuses_if_path_selector_changes_branch_during_lock(tmp_path, monkeypatch, capsys):
    init_git_repo(tmp_path)
    worktree = tmp_path / "manual"
    git(tmp_path, "worktree", "add", "-b", "manual", str(worktree))
    monkeypatch.chdir(tmp_path)

    @contextmanager
    def switch_branch(root, slug):
        git(worktree, "switch", "-c", "replacement")
        yield

    monkeypatch.setattr(worktree_target, "feature_operation_lock", switch_branch)
    assert main(["teardown", str(worktree), "--force"]) == 1
    assert "worktree target changed" in capsys.readouterr().err
    assert worktree.is_dir()
