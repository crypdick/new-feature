"""Define help text for the command-line interface."""

from __future__ import annotations

TOP_LEVEL_EPILOG = """\
Workflow:
  new-feature my-feature --no-agent
  cd .worktrees/my-feature          # edit and commit here
  cd ../..                         # return to the repository root
  new-feature merge my-feature
  new-feature teardown my-feature

Use --agent codex or --agent claude to launch an agent in the worktree.
Run lifecycle commands from the original checkout or any managed feature worktree.
new-feature NAME is shorthand for new-feature create NAME.

Options: new-feature COMMAND --help
Configuration and docs: https://new-feature.ricardodecal.com/
"""

CREATE_DESCRIPTION = """\
Create a feature worktree, allocate its environment, and run setup.
Repeating an active name reuses the worktree without rerunning setup.
Tear down a merged feature before reusing its name.
An agent launches only with --agent or a configured default_agent.
"""

CREATE_EPILOG = """\
Examples:
  new-feature my-feature --agent codex
  new-feature my-feature --no-agent
  new-feature create my-feature --dry-run

Codex and Claude Code child sessions infer --no-agent unless --agent is explicit.
Use --no-agent in other agent runners. Set tool workdir to the printed path.
Use new-feature exec NAME -- COMMAND to run with the feature's saved environment.
Run from the original checkout or a managed feature worktree.
"""

SETUP_DESCRIPTION = """\
Launch an agent to configure this repository. Select one with --agent or default_agent.
Setup adds local ignore rules. The agent asks for approval before further edits
or installing optional hooks.
"""

MERGE_DESCRIPTION = """\
Check and merge a worktree's branch into its target. Requires clean feature and target checkouts.
For unmanaged worktrees, use the name or path shown by list.
--include-untracked copies local files, including ignored files, without committing them.
--ignore-dirty stashes uncommitted target changes during the merge and restores them after.
Built-in temporary paths and safe_to_delete patterns are excluded.
For targets in protected_branches, open a merge or pull request instead.
Failed checks stop the merge. The command pushes only when push = true.
With auto-teardown = true, success runs normal teardown after any push.
Teardown failure leaves the merge intact and returns nonzero.
Run from the original checkout or a managed feature worktree. Automatic teardown
refuses other processes inside the feature worktree, including your shell;
otherwise, use teardown afterward.
"""

TEARDOWN_DESCRIPTION = """\
Run cleanup, then remove the worktree and any owned branch. Refuse dirty or unmerged work
and same-user processes inside the worktree unless --force is supplied.
Local files need identical target copies unless covered by built-in temporary
patterns or safe_to_delete. Unpreserved local files stop normal removal.
Use --dry-run to preview cleanup, removal, and refusals without changing resources. Cleanup failure stops removal even with --force.
For unmanaged worktrees, use the name or path shown by list. Configured cleanup
is skipped. The local branch is removed unless it is the configured target.
Run from the original checkout or a managed feature worktree.
"""

LIST_DESCRIPTION = """\
Show managed features and unmanaged Git worktrees, with their branches and paths.
Use --json for versioned machine-readable state.
Run from the original checkout or a managed feature worktree.
"""

DOCTOR_DESCRIPTION = """\
Find stale records, missing branches or worktrees, and configuration drift.
Exit nonzero while issues remain. Repair never deletes unmerged work.
Repair removes stale state; it does not recreate missing worktrees.
Use --json for machine-readable state; --repair --json reports remaining features.
Run from the original checkout or a managed feature worktree.
"""

EXEC_DESCRIPTION = """\
Run an executable with its arguments in a ready managed feature worktree.
Restore the recorded environment, inherit standard streams, and return its exit status.
No implicit shell; pass sh -c explicitly for shell syntax. Names normalize to exact slugs.
Concurrent exec commands are allowed; lifecycle changes are refused until commands exit.
"""
