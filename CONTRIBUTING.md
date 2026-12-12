# Contributing

We develop on more than one machine (a Mac and a Windows PC), so the rules
below exist to keep every copy in sync with `main` and with each other.

## One-time setup on each machine

```sh
git config core.hooksPath .githooks   # enable the Conventional Commits hook
git config pull.rebase true           # pull = fetch + rebase, never a merge bubble
git config rebase.autoStash true      # stash and restore local edits around a rebase
git config fetch.prune true           # drop branches that were deleted on GitHub
```

Keep `.env` (API keys) and `.venv/` local. Both are in `.gitignore`; never
commit them or copy them between machines.

## Commit messages: Conventional Commits

Every commit, and every pull request title, follows
[Conventional Commits 1.0](https://www.conventionalcommits.org/en/v1.0.0/):

```
<type>(<optional scope>): <description>

<optional body>

<optional footer, e.g. BREAKING CHANGE: ...>
```

| type       | use it for                                         |
|------------|----------------------------------------------------|
| `feat`     | a new feature                                       |
| `fix`      | a bug fix                                           |
| `docs`     | documentation only                                  |
| `style`    | formatting, no code change                          |
| `refactor` | code change that is neither a fix nor a feature     |
| `perf`     | performance                                         |
| `test`     | adding or fixing tests                              |
| `build`    | packaging, dependencies, `pyproject.toml`           |
| `ci`       | GitHub Actions and other CI config                  |
| `chore`    | anything else that doesn't touch the package        |
| `revert`   | reverting an earlier commit                         |

Suggested scopes: `macos`, `windows`, `backends`, `agent`, `generation`,
`deepseek`, `controller`, `vision`, `accessibility`, `killswitch`.
Add `!` after the type or scope for a breaking change:
`feat(controller)!: rename click() to press()`.

Examples:

```
feat(windows): add UIA fallback for minimised windows
fix(killswitch): stop listener thread on Ctrl+Shift+P
docs: explain detection and action modes
```

The `.githooks/commit-msg` hook rejects a bad message locally, and CI checks
every commit and the pull request title again.

## Sync workflow: short branches, rebase often, merge through CI

1. **Start from fresh `main`.**
   ```sh
   git switch main
   git pull
   git switch -c feat/short-topic      # or fix/..., docs/..., etc.
   ```
2. **Commit small and push often**, at least before you leave a machine:
   ```sh
   git push -u origin HEAD
   ```
   Every push runs CI (pytest on macOS and Windows, plus the commit check).
3. **Stay current with `main`** while the branch lives:
   ```sh
   git fetch
   git rebase origin/main
   git push --force-with-lease          # only ever on your own branch
   ```
4. **Open a pull request** with a Conventional Commit title. Merge it with
   **Squash and merge** once CI is green; the PR title becomes the commit on
   `main`. Keep branches to a day or two.
5. **After the merge, on every machine:**
   ```sh
   git switch main
   git pull
   git branch -d feat/short-topic
   ```

Switching machines mid-task: push the branch on the first machine, then on the
second run `git fetch && git switch feat/short-topic` (or `git pull` if you
already have it). Never work on the same branch on both machines at once
without pushing and pulling in between.

Never push directly to `main`, and never force-push `main`.

## Tests

```sh
pip install -e ".[dev,deepseek,anthropic,mcp]"
pytest -q
```

Unit tests use the fake backend, so they need no real mouse, keyboard or API
key. Real-device checks live in `examples/mac_smoke_test.py` and
`examples/win_smoke_test.py`; run them by hand on the matching machine.
