# Phase 7 — Releasing

Pushing a version tag runs all tests, builds the package and publishes it to PyPI. The workflow is `.github/workflows/release.yml`.

## 1. One-time setup

PyPI's *trusted publishing* lets GitHub publish without a stored password or token.

1. Sign in to [pypi.org](https://pypi.org) and open **Your projects → Publishing**.
2. Add a pending publisher for GitHub with these values:

   | Field | Value |
   | --- | --- |
   | PyPI project name | `invariant-cli` |
   | Owner | `mkamrul9` |
   | Repository name | `invariant-data-integrity` |
   | Workflow name | `release.yml` |
   | Environment name | `pypi` |

3. On GitHub, open **Settings → Environments** and create an environment named `pypi`. Add yourself as a required reviewer if you want to confirm each release.

## 2. Each release

1. Set the new version in `src/invariant/__init__.py`. The package takes its version from there.
2. Describe the changes in `CHANGELOG.md`.
3. Merge to `main` and wait for CI to pass. Only this run installs the package on macOS. The release does not, because GitHub can run out of Macs and the release would then fail.
4. Tag that commit and push the tag:

   ```bash
   git tag v0.1.0
   git push origin v0.1.0
   ```

The release stops if a test fails or if the tag does not match the package version.

Until the first version is on PyPI, the README and `docs/05-command-line.md` install the package from the tag on GitHub. After that, change both to `pip install invariant-cli`.

A version on PyPI can never be replaced, only followed by a new one. To rehearse, build and inspect the package locally:

```bash
python -m build
twine check --strict dist/*
```
