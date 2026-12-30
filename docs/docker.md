# Run loupe in Docker

Releases after 0.6.0 publish two container images of loupe to GitHub's container registry:

| Image | What's in it | Size |
| --- | --- | --- |
| `ghcr.io/devfrankduah/loupe:0.18.0` | loupe and Chromium's headless shell, for markup and rendered scans | about 640 MB, a 240 MB download |
| `ghcr.io/devfrankduah/loupe:0.18.0-slim` | loupe without a browser, for markup scans | about 135 MB, a 50 MB download |

Each release adds its version and the version with `-slim`, and no other tag. There's no `latest` to move under you, so an image changes only when you change the tag you name. Use the newest version: an older image isn't rebuilt, so it keeps the packages it was released with. An image named by the digest `docker pull` prints, as in `ghcr.io/devfrankduah/loupe@sha256:...`, can't change at all. The registry has them for linux/amd64; on a Mac with Apple silicon, [build them](#build-the-images-yourself) for arm64.

Both run loupe as an unprivileged user, uid 10001, with tini as process 1. Everything after the image's name is passed to loupe, and the container exits with loupe's [exit code](https://github.com/devfrankduah/loupe#exit-codes). Neither has pip: it's taken out once loupe is installed, since loupe never runs it. Each build takes Debian's security fixes as of that day, and CI fails a build that still has a high or critical vulnerability with a fix available, or anything shaped like a credential.

## A markup scan

```
docker run --rm ghcr.io/devfrankduah/loupe:0.18.0-slim https://example.com/
```

The full image scans markup the same way. The slim one can't render: given `--render`, loupe stops with exit code 2 and says Playwright is missing.

## A rendered scan

loupe starts Chromium in its sandbox, and in a container the sandbox needs the seccomp profile in [`docker/seccomp.json`](../docker/seccomp.json). Fetch it from the release you run, then give it to Docker:

```
curl -fsSL -o loupe-seccomp.json https://raw.githubusercontent.com/devfrankduah/loupe/v0.18.0/docker/seccomp.json
docker run --rm --security-opt seccomp=loupe-seccomp.json ghcr.io/devfrankduah/loupe:0.18.0 --render https://example.com/
```

## Chromium's sandbox

The sandbox holds each page Chromium renders in a process that can't read the container's files or start programs, so a page that exploited a bug in Chromium's renderer would be stuck there. [threat-model.md](threat-model.md#chromium-running-a-hostile-page) says what it guards against. Chromium builds it from namespaces and a seccomp filter of its own, and the `clone` and `unshare` calls that make namespaces are ones Docker's default seccomp profile refuses. `docker/seccomp.json` is that default profile, from [moby/profiles](https://github.com/moby/profiles) at `seccomp/v0.3.0`, with one rule added that allows those two calls and `chroot`, which Chromium makes inside the namespaces and which the default allows only to a container holding the `SYS_CHROOT` capability. Nothing else in it changes, and a test holds it to that. The profile is from the Moby project, under the Apache License 2.0, whose text is in [`docker/seccomp.LICENSE`](../docker/seccomp.LICENSE).

Without the profile, the scan still runs, but Chromium runs without its sandbox, and loupe says so as it does anywhere the sandbox can't start: once on stderr, and in a note on each page's results. Don't reach for `--privileged`, `--cap-add SYS_ADMIN`, `--security-opt seccomp=unconfined` or `--security-opt apparmor=unconfined` to get it started. Each one turns off far more of what Docker guards than the one rule does.

If loupe still says the sandbox didn't start, something on the host is refusing the namespaces, and pages render without the sandbox as the threat model describes.

## Harden the container

Neither image needs anything Docker gives a container by default beyond what this takes away, so run it as:

```
docker run --rm --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges \
  --security-opt seccomp=loupe-seccomp.json ghcr.io/devfrankduah/loupe:0.18.0 --render https://example.com/
```

- `--read-only` mounts the image's file system read-only, so nothing a page gets to run can change loupe, Chromium or anything else in the image. loupe writes nothing of its own there.
- `--tmpfs /tmp` gives the container a writable `/tmp` in memory, gone when it stops. Chromium keeps the profile of each render there. A markup scan doesn't need it, and doesn't mind it.
- `--cap-drop ALL` takes away every Linux capability. The image's user holds none anyway, so this only takes away what a process in the container could otherwise get back.
- `--security-opt no-new-privileges` stops any process in the container from gaining privileges, through a setuid program or otherwise. Chromium's sandbox needs no privileges, and sets the same flag on itself.
- The seccomp profile, for a rendered scan, as above. Leave it out and Docker's default profile applies, which the slim image and a markup scan need no more than: a rendered scan still runs, without Chromium's sandbox, and says so.

A folder you mount to save results, as below, stays writable. This repository's CI runs every container this way on GitHub's Ubuntu runners. A script inside each checks that it holds no capability, can't gain privileges, has a seccomp filter in force and can write only to `/tmp`. CI renders the test page with the profile and fails if the sandbox doesn't start, and renders it again with Docker's default profile alone and fails unless it renders unsandboxed and says so.

## Save the results

Mount a folder for loupe to write into, and name the files inside it:

```
mkdir -p loupe-results
docker run --rm --user "$(id -u):$(id -g)" -v "$PWD/loupe-results:/out" ghcr.io/devfrankduah/loupe:0.18.0-slim \
  --json-output /out/results.json --html-output /out/report.html https://example.com/
```

`--user` runs loupe as you, so on Linux it can write to the folder and the files it writes are yours. Docker Desktop maps the owner itself, but the flag does no harm there. Mount only a folder for the results: a rendered scan runs the page's scripts, so keep everything else of yours out of the container's reach. [json.md](json.md) and [html-report.md](html-report.md) describe the two files.

## Pages on this machine

loupe refuses private and loopback addresses unless given `--allow-private-addresses`, and inside a container `localhost` is the container itself. To scan a site served on your own machine with Docker Desktop, use `host.docker.internal`, which reaches the machine's `localhost`:

```
docker run --rm ghcr.io/devfrankduah/loupe:0.18.0-slim --allow-private-addresses http://host.docker.internal:8000/
```

On Linux, `--network host` puts the container on the machine's own network, where `127.0.0.1` is the machine:

```
docker run --rm --network host ghcr.io/devfrankduah/loupe:0.18.0-slim --allow-private-addresses http://127.0.0.1:8000/
```

Either way, a page loupe renders can reach what your machine serves, as it could if loupe ran outside Docker with the same option.

## Build the images yourself

From a checkout of this repository:

```
docker build --target slim --tag loupe:slim .
docker build --tag loupe .
```

The full image is the default target. The build installs loupe from the checkout, and its dependencies only from the GitHub Action's locks in `.github/`, pinned and checked by hash. The base is the Python 3.13 image of Debian 12, pinned by digest, since on Debian 13 the graphics library Chromium needs brings Mesa's drivers and LLVM with it, about 195 MB that a headless browser never uses. The image installs Playwright's list of libraries for Chromium, without the X server and fonts that `playwright install --with-deps` adds for headed browsers. A checkout's `docker/seccomp.json` is the profile to give the image you built. CI builds both images on every push to `main` and every pull request, and scans the blender test page with each. [`.github/workflows/docker.yml`](../.github/workflows/docker.yml) builds the registry's images the same way, from the release's tag, when a release is published and at no other time, and pushes them only once each reports the release's version. It attaches an SBOM and build provenance to each and signs it, and [verifying-releases.md](verifying-releases.md) says how to check them.
