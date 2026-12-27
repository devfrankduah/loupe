# Releasing

loupe is published to PyPI as `loupe-scan` by [`.github/workflows/release.yml`](../.github/workflows/release.yml), and only when a GitHub release is published. The workflow uses PyPI's [trusted publishing](https://docs.pypi.org/trusted-publishers/): PyPI trusts that one workflow, running in this repository's `pypi` environment, to upload the project, so no API token is ever created or stored. It first refuses a release whose tag isn't on a commit on `main`, or isn't `v` followed by the package's version, then builds the sdist and the wheel, checks them with `twine check --strict`, and, in a separate job that alone can ask for the upload token, uploads them with a PEP 740 attestation for each. A last job, once PyPI has them, signs both files with Sigstore's keyless signing and attaches them and their bundles to the GitHub release. It's the only job that can change the release.

The same release starts [`.github/workflows/docker.yml`](../.github/workflows/docker.yml), which builds the two container images from the release's tag and pushes them to GitHub's container registry as `ghcr.io/devfrankduah/loupe:VERSION` and `VERSION-slim`. It refuses a tag off `main` or a mismatched tag the same way, and checks each image reports the version before pushing it with an SBOM and build provenance attached. Its token is the workflow's own, allowed to read the repository and write packages, and it reaches only the step that pushes. A second job, the only one that can ask for an OpenID Connect token, then signs each image by its digest with cosign's keyless signing. [docker.md](docker.md) says how to run the images, and [verifying-releases.md](verifying-releases.md) how to check the attestations, the signatures, the SBOMs and the provenance.

Docker Hub, where BuildKit's image, the base image and the SBOM scanner come from, now and then refuses a pull for a minute or two, even one that needs no account. So each command in the Docker workflow that pulls from it runs through [`.github/scripts/retry.sh`](../.github/scripts/retry.sh), which tries it up to four times, 15, 45 and 135 seconds apart, and CI's image builds do the same. Every image is pinned by its digest, so a try that pulls again gets the same image, and the signing job signs the digests the last try pushed. If all four tries fail, wait a few minutes and re-run only the failed jobs with `gh run rerun RUN_ID --failed`, which builds and signs the same tagged commit. Don't publish another release for it.

## One-time setup

Only the project's owner can do these, and nothing is published until the first release. The first, on pypi.org, is the one step required before it. The second, on GitHub, is optional, and the third comes after the first release that pushes the container images.

1. On PyPI, add a pending publisher, which lets the first release create the project. Sign in, open your account's Publishing settings, and add a GitHub publisher with:
   - PyPI project name: `loupe-scan`
   - Owner: `devfrankduah`
   - Repository name: `loupe`
   - Workflow name: `release.yml`
   - Environment name: `pypi`

   PyPI's guide is [Creating a PyPI project with a Trusted Publisher](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/). A pending publisher doesn't reserve the name: if someone else registers `loupe-scan` before the first release, the pending publisher stops working. Once the project exists, its publishers are managed from the project's own settings, as in [Adding a Trusted Publisher to an existing PyPI project](https://docs.pypi.org/trusted-publishers/adding-a-publisher/).
2. Optionally, on GitHub, set up the `pypi` environment with an approval gate. Without this step, GitHub creates the environment itself on the release workflow's first run, as [Managing environments for deployment](https://docs.github.com/en/actions/managing-workflow-runs-and-deployments/managing-deployments/managing-environments-for-deployment) says, with no protection rules, so the publish job runs with no approval gate. Adding yourself as a required reviewer, then or later, adds the gate: every publish after that waits for your approval. Limiting its deployments to tags matching `v*` keeps anything else from using it. Both are in the repository's Settings, under Environments, and PyPI strongly recommends restricting the environment like this. With the GitHub CLI signed in as the repository's owner, these two commands create the environment, or update the one GitHub made, with you as its required reviewer, `56163058` being your GitHub user id, and deployments limited to tags matching `v*`:

   ```
   gh api --method PUT repos/devfrankduah/loupe/environments/pypi --input - <<'EOF'
   {"reviewers": [{"type": "User", "id": 56163058}], "deployment_branch_policy": {"protected_branches": false, "custom_branch_policies": true}}
   EOF
   gh api --method POST repos/devfrankduah/loupe/environments/pypi/deployment-branch-policies -f name='v*' -f type=tag
   ```

   `gh api repos/devfrankduah/loupe/environments/pypi` shows the result.

3. After the first release that pushes the container images, make them public. GitHub creates the `loupe` package private the first time the Docker workflow pushes to it, linked to this repository by the `org.opencontainers.image.source` label the `Dockerfile` sets. Open the package from the Packages tab of your GitHub profile, and in its Package settings, under Danger Zone, change its visibility to public. Until then, `docker pull` works only for you, signed in to `ghcr.io`.

There's no token or secret to add anywhere.

## Settings that protect releases

The workflows check what they can, but a few protections are repository settings, which only the owner can change. The release workflows build only a commit on `main`; these keep that commit and its tag from changing after the fact. Each command needs `gh` signed in as the owner.

A ruleset on release tags, so a `v*` tag can't be moved or deleted once it's pushed:

```
gh api --method POST repos/devfrankduah/loupe/rulesets --input - <<'EOF'
{"name": "Release tags", "target": "tag", "enforcement": "active",
 "conditions": {"ref_name": {"include": ["refs/tags/v*"], "exclude": []}},
 "rules": [{"type": "deletion"}, {"type": "update"}, {"type": "non_fast_forward"}]}
EOF
```

`main` should refuse force pushes and deletion. Its branch protection does, which `gh api repos/devfrankduah/loupe/branches/main/protection --jq '.allow_force_pushes.enabled, .allow_deletions.enabled'` shows as `false` twice.

Dependabot security updates, which open a pull request when a dependency has a fix for a known vulnerability. They need Dependabot alerts, which are on:

```
gh api --method PUT repos/devfrankduah/loupe/automated-security-fixes
```

The approval gate on the `pypi` environment, in step 2 above, completes them.

## Each release

1. Make sure `main` is green and that `src/loupe_scan/_version.py` holds the version to release.
2. In `CHANGELOG.md`, rename the `Unreleased` heading to the version and the date, as in `0.2.0 (27 November 2026)`, and check that `CITATION.cff` has the same version and an abstract that still describes loupe, and that `server.json` gives the version twice, for the server and for its PyPI package. Change the release tag that `docs/ci.md`, `docs/getting-started.md` and `docs/docker.md` name to the new one. Commit and push, and wait for the tests to pass.
3. On GitHub, draft a release with a new tag, `v` followed by the version, such as `v0.2.0`, on `main`, and publish it. A pre-release publishes too, so use one only for a version PyPI should treat as a pre-release, such as `0.3.0rc1`.
4. The Release and Docker workflows run. If the `pypi` environment has a required reviewer, approve the publish job when it asks. If the upload breaks off, run the failed jobs again with `gh run rerun RUN_ID --failed`. PyPI takes each file once, so a rerun passes over one it has and adds the other, while a first try that finds a file there fails.
5. Check the project at [pypi.org/project/loupe-scan](https://pypi.org/project/loupe-scan/), and install it from PyPI in a fresh virtual environment to try it. Pull both images and run each with `--version`. Run the checks in [verifying-releases.md](verifying-releases.md) on the new version.

PyPA's guide to this kind of workflow is [Publishing package distribution releases using GitHub Actions](https://packaging.python.org/en/latest/guides/publishing-package-distribution-releases-using-github-actions-ci-cd-workflows/), and [Using a Trusted Publisher](https://docs.pypi.org/trusted-publishers/using-a-publisher/) covers the workflow side.
