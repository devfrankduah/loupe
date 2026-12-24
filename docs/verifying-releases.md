# Check a release before you run it

Every file on PyPI, every file attached to a GitHub release and every container image a loupe release publishes can be traced to this repository's release workflows and the tag they built. Here's how to check each one yourself, and where to read the repository's OpenSSF Scorecard results.

## The package on PyPI

[`.github/workflows/release.yml`](../.github/workflows/release.yml) uploads the wheel and the sdist with a [PEP 740](https://peps.python.org/pep-0740/) attestation for each. The attestation is signed through Sigstore with the workflow's own identity, and PyPI keeps it beside the file. Every release on PyPI has one, back to 0.2.0.

[pypi-attestations](https://github.com/trailofbits/pypi-attestations) downloads a file and its attestation from PyPI, checks the file against it, and checks it was signed by a workflow in this repository:

```
python -m pip install pypi-attestations
pypi-attestations verify pypi --repository https://github.com/devfrankduah/loupe pypi:loupe_scan-0.17.2-py3-none-any.whl
pypi-attestations verify pypi --repository https://github.com/devfrankduah/loupe pypi:loupe_scan-0.17.2.tar.gz
```

Each prints `OK:` and the file's name. If a different repository signed the file, it fails with the name of the one that did:

```
Verification failed: provenance was signed by repository "someone-else/loupe", expected "devfrankduah/loupe"
```

## The files on the GitHub release

From 0.10.0 on, once PyPI has the wheel and the sdist, the release workflow signs each one with Sigstore and attaches both to the GitHub release, each with its Sigstore bundle beside it as `FILE.sigstore.json`. The bundle holds the signature and a short-lived certificate naming the workflow and the tag it ran for, so a file from the release page can be checked without PyPI. With cosign 3 installed, in an empty folder:

```
gh release download v0.17.2 --repo devfrankduah/loupe
cosign verify-blob loupe_scan-0.17.2-py3-none-any.whl \
  --bundle loupe_scan-0.17.2-py3-none-any.whl.sigstore.json \
  --certificate-identity https://github.com/devfrankduah/loupe/.github/workflows/release.yml@refs/tags/v0.17.2 \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

and the same for `loupe_scan-0.17.2.tar.gz`. Each prints `Verified OK`. A file with a single byte changed fails with `invalid signature when validating ASN.1 encoded signature`, and one signed by any other workflow or tag fails on the identity. Releases before 0.10.0 have no files attached.

From 0.13.0 on, the release has the package's CycloneDX SBOM as well, `loupe_scan-VERSION.cdx.json`, signed the same way, so check it with the same command and its own bundle. It lists the wheel, as `pkg:pypi/loupe-scan@VERSION`, and each package the GitHub Action's lock, `.github/action-requirements.txt`, pins for it, at the version pinned, with what each depends on: what `pip install loupe-scan` held when the lock was compiled. `pip install` resolves the dependencies again for you, so yours may be newer. The extras aren't in it. The release workflow writes it with [`.github/scripts/make_sbom.sh`](../.github/scripts/make_sbom.sh) and fails unless it lists exactly those packages. It holds no time or serial number, so the same wheel and lock always give the same file, and CI writes and checks one on every run.

## Building the wheel yourself

From 0.13.0 on, the wheel is reproducible. The release workflow builds it with `SOURCE_DATE_EPOCH` set to the tagged commit's time, so every file in it carries that time, then builds it again from another copy of the checkout and stops unless the two wheels are the same, byte for byte. CI does the same on every run, with [`.github/scripts/build_twice.sh`](../.github/scripts/build_twice.sh). So you can build a release's wheel from its tag, with the tools its lock pins, and get the file PyPI serves:

```
git clone --depth 1 --branch v0.17.2 https://github.com/devfrankduah/loupe && cd loupe
python3.13 -m venv /tmp/loupe-build && /tmp/loupe-build/bin/pip install --require-hashes -r .github/release-requirements.txt
SOURCE_DATE_EPOCH="$(git log -1 --format=%ct)" /tmp/loupe-build/bin/python -m build --no-isolation --outdir /tmp/loupe-dist
/tmp/loupe-build/bin/pip download loupe-scan==0.17.2 --no-deps --only-binary :all: --dest /tmp/loupe-pypi
cmp /tmp/loupe-dist/loupe_scan-0.17.2-py3-none-any.whl /tmp/loupe-pypi/loupe_scan-0.17.2-py3-none-any.whl
```

`cmp` prints nothing when they match. The sdist isn't reproducible this way: its tar keeps each file's own time, which a clone sets to when it ran.

## The container images

[`.github/workflows/docker.yml`](../.github/workflows/docker.yml) pushes `ghcr.io/devfrankduah/loupe:VERSION` and `VERSION-slim` with two attestations attached to each: an SPDX SBOM listing the image's packages, and SLSA provenance recording how it was built, from which commit. Then a separate job signs each image by its digest with [cosign](https://github.com/sigstore/cosign)'s keyless signing, so the signature covers the attestations too. Images from 0.8.0 on have all three. 0.7.0's images have only the provenance BuildKit adds by default, at its min level, which leaves out the build steps, and no SBOM or signature.

### The signature

The certificate in a keyless signature names the workflow that signed and the tag it ran for, so check both. With cosign 3 installed:

```
cosign verify ghcr.io/devfrankduah/loupe:0.17.2 \
  --certificate-identity https://github.com/devfrankduah/loupe/.github/workflows/docker.yml@refs/tags/v0.17.2 \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

and the same again for `0.17.2-slim`. cosign looks the tag up, then checks the signature of the digest it points to. To run exactly what you checked, run the image by that digest, as in `ghcr.io/devfrankduah/loupe@sha256:...`, since a tag can be moved and a digest can't.

### The SBOM

`docker buildx imagetools inspect` reads attestations from the registry without pulling the image. This lists every package in the image with its version, loupe's dependencies and Debian's packages alike:

```
docker buildx imagetools inspect ghcr.io/devfrankduah/loupe:0.17.2 \
  --format "{{ range .SBOM.SPDX.packages }}{{ .name }}@{{ .versionInfo }}{{ println }}{{ end }}"
```

`--format "{{ json .SBOM.SPDX }}"` prints the whole SPDX document, for a scanner that reads one.

### The provenance

The provenance is at BuildKit's max level. It holds the Dockerfile, every build step, the digest of each image the build pulled and the commit it built from. This prints the commit:

```
docker buildx imagetools inspect ghcr.io/devfrankduah/loupe:0.17.2 \
  --format "{{ .Provenance.SLSA.runDetails.metadata.buildkit_metadata.vcs.revision }}"
```

It should be the commit the release's tag names, which `git rev-list -n 1 v0.17.2` prints in a clone. `--format "{{ json .Provenance.SLSA }}"` prints all of it.

## SLSA build level

By our reading of [SLSA 1.0](https://slsa.dev/spec/v1.0/levels)'s build track, the files on PyPI, the files on the GitHub release and the images all reach Build Level 2: they're built on GitHub's hosted runners, and each carries provenance signed with the workflow's own identity, which the checks above verify. They don't reach Level 3, which needs the signing kept out of reach of the project itself, as a builder in a separate, trusted workflow does. Here the jobs that sign are in this repository's own workflows. The jobs that build can't get a signing token, since only the jobs that publish and sign are given one, but whoever could change `release.yml` on `main` and publish a release could sign what they liked. [releasing.md](releasing.md#settings-that-protect-releases) lists the settings that narrow who can. The reproducible wheel adds a check SLSA's levels don't ask for: anyone can build it again from the tag and compare it with PyPI's, byte for byte.

## OpenSSF Scorecard

[`.github/workflows/scorecard.yml`](../.github/workflows/scorecard.yml) runs [OpenSSF Scorecard](https://github.com/ossf/scorecard)'s checks of this repository's practices every Monday, on each push to `main`, and when it's run by hand. It doesn't publish them to the Scorecard API, so there's no badge. Anyone signed in to GitHub can download a run's results as a SARIF file from the run's artifacts, for five days. People with write access to the repository also see them in its Security tab, under Code scanning.

## CodeQL

[`.github/workflows/codeql.yml`](../.github/workflows/codeql.yml) runs GitHub's [CodeQL](https://codeql.github.com/) analysis of loupe's Python, the JavaScript in the extension and the renderer, and the workflows themselves, every Tuesday, when [`.github/workflows/security.yml`](../.github/workflows/security.yml) calls it with the rest of the weekly security checks, and when it's run by hand. It doesn't run on pushes or pull requests, which keeps Actions minutes down, so an alert can take up to a week to appear. Its results go to the same place as Scorecard's: the Security tab, under Code scanning, for people with write access.
