# Offline Agency GitHub Actions

`release.yml` publishes a GitHub Release from the exact commit that passed a repository's CI. It runs on GitHub.com and works with public and private repositories. It uses the caller's `GITHUB_TOKEN`.

## Use the release workflow

Add this job alongside your existing `test` job. If several jobs must pass before publication, list their IDs in `needs`. The caller must receive pushes on its default branch.

```yaml
  release:
    needs: test
    if: github.event_name == 'push' && github.ref == format('refs/heads/{0}', github.event.repository.default_branch)
    permissions:
      contents: write
    uses: offline-agency/package-skeleton-laravel/.github/workflows/release.yml@release-workflow-v1
```

Give ordinary CI jobs `contents: read`. Grant `contents: write` on the release job so it can push the tag and create the release. You can pin the workflow to a full commit SHA. The workflow loads its scripts at the same revision.

## Version rules

The workflow reads all commits since the highest reachable stable `vMAJOR.MINOR.PATCH` tag. The largest applicable bump wins. For the first release the baseline is `0.0.0`.

| Commit change | Release |
| --- | --- |
| Breaking header such as `feat(api)!:`, or a `BREAKING CHANGE:` / `BREAKING-CHANGE:` footer | Major from 1.0 onwards, minor before 1.0 |
| `feat:` | Minor |
| `fix:`, `perf:`, `refactor:`, `revert:` | Patch |
| Only documentation, tests, CI, chores, or other unrecognized commit types | Skip |

Scopes are supported. A manual `v1.0.0` tag opts into stable major increments. Prerelease and floating tags such as `v1` are excluded from version calculation.

## Retries and publication

Each caller has its own release queue. The workflow skips superseded runs and commits removed from the default branch. It reserves a version by pushing an annotated tag at the tested SHA, then requests generated release notes from GitHub.

Re-running the same commit completes an interrupted publication. A published version is left intact. Repairing an older release preserves the latest-release designation. Manual tags and drafts stay under maintainer control.

## Development

Run `python3 -m unittest discover -s tests -v` from the `release-workflow-v1` branch with Python 3.11+ and Git. The tests exercise real local repositories and simulate the GitHub Releases API.
