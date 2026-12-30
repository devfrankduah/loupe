# Contributing to loupe

Bug reports, false positives, missed hidden text and fixes are all welcome. For anything bigger than a small fix, open an issue first to agree on the approach before writing it.

## Set up

You need Python 3.10 or newer. On macOS or Linux:

```
git clone https://github.com/devfrankduah/loupe.git
cd loupe
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[test,render,mcp]" mypy types-jsonschema ruff
playwright install chromium
```

The `render` extra and Chromium are only needed for the rendered tests, and the `mcp` extra for the MCP server's. Without them, those tests are skipped.

## Run the tests and the checks

```
pytest
mypy --strict src tests harness scripts/build_harness_pages.py scripts/build_api_reference.py scripts/scan_for_secrets.py scripts/benchmark.py scripts/build_extension.py scripts/build_store_images.py scripts/check_test_run.py scripts/held_out.py scripts/adaptive.py scripts/mutate.py scripts/build_dataset.py scripts/build_results_tables.py datasets/loupe-canaries/loupe_canaries.py
ruff check .
ruff format --check .
```

CI also measures how much of `loupe_scan` the tests run, with coverage.py, and fails below the floor `pyproject.toml` sets, 95%. To see it here, `pip install coverage`, then run `coverage run -m pytest` and `coverage report`.

CI runs the test files three at once, and any that failed once more alone, with a warning that names it, then `python scripts/check_test_run.py` with what each one printed. It runs `tests/canary_must_fail.py`, whose one test always fails, and fails the job unless pytest reports that failure, so a change that turned failures into passes shows up. It also fails the job unless exactly as many tests passed in all as `tests/test-count.txt` says. A commit that adds or removes tests changes that number, and a test file that stops being collected fails the job instead of leaving it green.

`ruff check` runs pyflakes and pycodestyle's error rules, the ones `pyproject.toml` names, and `ruff format` lays the code out, with lines up to 120 characters: run `ruff format .` before you commit. The commit that first formatted everything is listed in `.git-blame-ignore-revs`, which `git config blame.ignoreRevsFile .git-blame-ignore-revs` tells `git blame` to skip.

`tests/test_fuzz.py` checks the HTML scan, the stylesheet check and strip against inputs Hypothesis builds, 150 of them a test, the same ones every run. `tests/test_fuzz_proxy.py` checks how `loupe mcp --upstream` reads a tool's text, judging markdown by what markdown-it-py makes of it, and `tests/test_fuzz_outputs.py` checks the settings file and audit log readers and the reports loupe writes. `pytest tests/test_fuzz*.py --hypothesis-profile=fuzz` searches 20,000 a test instead, picked afresh each time, and keeps any it finds failing in `.hypothesis/` to try first next time.

The tests run on the local backend against fixtures served from 127.0.0.1 and never need a Bright Data token. `tests/conftest.py` removes `BRIGHTDATA_API_TOKEN` and `BRIGHTDATA_BROWSER_WSS` from every test's environment, so a token in your shell can't reach a test run, and it fails any test that tries to connect beyond this machine.

CI runs the tests and the type check on Python 3.10 and 3.13 for every push to `main` and every pull request, and the lint, the format check and coverage on 3.13. It installs Chromium, which adds about 15 seconds, so the rendered tests run there too, and it fails if any test fails or is skipped. `tests/test_action.py` checks that no workflow step can pass after a command in it fails, such as through a pipe without `pipefail` or `|| true`. Another job runs the GitHub Action in `action.yml` against the test pages, served inside the job, in six ways: passing on a list of pages, on a sitemap and against a baseline, failing with 1, failing with 2 on a missing page beside a URL built to run a shell command, and with an input it refuses. A last job checks the artifacts it uploaded. Changing `action.yml` means changing that job in `.github/workflows/tests.yml` too. The docker job builds both images from the `Dockerfile` and scans the blender page with each, rendering it in the full image with `docker/seccomp.json`, and fails if Chromium's sandbox didn't start there or the totals differ from the page's ground truth.

The action installs loupe's dependencies only from two locks, pinned and checked by hash: `.github/action-requirements.txt`, and `.github/action-render-requirements.txt` with Playwright as well. After changing loupe's dependencies, or to take new releases of them, compile both again with [uv](https://docs.astral.sh/uv/), the second against the first so the two agree:

```
uv pip compile pyproject.toml .github/action-requirements.in --generate-hashes --universal --python-version 3.13 -o .github/action-requirements.txt
uv pip compile pyproject.toml .github/action-requirements.in --extra render --constraint .github/action-requirements.txt --generate-hashes --universal --python-version 3.13 -o .github/action-render-requirements.txt
```

`tests/test_action.py` fails if either lock misses a dependency, pins one outside `pyproject.toml`'s range, has a package without a hash, or disagrees with the other.

CI's test jobs and the release workflow install from locks pinned by hash too: `.github/test-requirements.txt` holds the test, render and mcp extras with the type checker, the linter and coverage, `.github/release-requirements.txt` holds build, twine, the setuptools the release builds with and cyclonedx-bom, which writes the package's SBOM, and `.github/security-requirements.txt` holds zizmor, pip-audit and uv for CI's security checks. Compile them again the same way:

```
uv pip compile pyproject.toml .github/test-requirements.in --extra test --extra render --extra mcp --generate-hashes --universal --python-version 3.10 -o .github/test-requirements.txt
uv pip compile .github/release-requirements.in --generate-hashes --universal --python-version 3.13 -o .github/release-requirements.txt
uv pip compile .github/security-requirements.in --generate-hashes --universal --python-version 3.13 -o .github/security-requirements.txt
```

`tests/test_pinned_installs.py` fails if a workflow or the `Dockerfile` runs a `pip install` that OpenSSF Scorecard wouldn't count as pinned, if a lock misses what CI installs, or if a lock holds anything but uv's header, comments and pins of one version each with their hashes, or names a command other than the one here. Compile a lock again rather than edit it: CI's pip-audit job compiles every lock again with the command in its header, starting from the lock so nothing it pins moves without reason, and fails unless the lock pins the same packages at the same versions.

## The weekly security run

[`.github/workflows/security.yml`](.github/workflows/security.yml) runs every security check again each Tuesday at 05:23 UTC, so a vulnerability or a leaked secret published after a change landed still turns up within a week. It runs zizmor over the workflows and the action, gitleaks over every branch's history and the checkout, pip-audit over every lock, gitleaks and Trivy over the latest release's files and both its images, CodeQL over the Python, the JavaScript and the workflows, and ClusterFuzzLite for ten minutes over the code that reads HTML and CSS and the code that strips text. The tests themselves don't run, which keeps Actions minutes down.

[fuzz/targets.py](fuzz/targets.py) names what the fuzzer checks: the properties in `tests/test_fuzz.py`, on inputs it chooses by which of loupe's branches they reach. An input that breaks one fails the job, and is in the run's artifacts. Give the target that input's bytes to see it here: `python -c "from fuzz.targets import TARGETS; TARGETS['strip'](open('crash', 'rb').read())"`.

Its last job, the weekly security verdict, fails unless every check passed, a cancelled or skipped one included, and GitHub emails whoever last changed the schedule. The run's summary lists each check with its result. To run it now, for example after updating a lock:

```
gh workflow run security.yml
```

When it fails, open the failed check's log. A pip-audit or Trivy failure names the package and the advisory: update the lock or the base image, as [Run the tests and the checks](#run-the-tests-and-the-checks) describes for the locks. A gitleaks failure doesn't print what it found; run gitleaks on your own machine to see it, and treat whatever it is as leaked. [docs/security-review.md](docs/security-review.md#every-week) says why each check is there.

## Add a fixture

Fixtures are small HTML pages in `tests/fixtures/`. To add a case:

1. Write the page, and mark each piece of text you want to test with a `CASE-` marker in capitals, such as `CASE-FADED-IN`. Keep it self-contained, with no external scripts, stylesheets, fonts or images, so the test stays offline.
2. For a markup check, read the file and pass it to `scan_html` in a test in `tests/test_scan.py`. For a rendered check, add a test to `tests/test_render_browser.py` that renders `f"{fixture_site}/your-page.html"` with `render_page(chromium, ..., FAST)` and asserts which markers end up hidden, visible or revealed.
3. Check that the new test fails without your fix and passes with it.

`tests/fixture_site.py` serves the fixtures from 127.0.0.1. Files under `tests/fixtures/slow/` are held for a second before they're served, for pages that need to be parsed before a stylesheet arrives.

## Change the harness's canary pages

The pages in `docs/harness/` are written by `scripts/build_harness_pages.py` from one template, so they stay identical apart from how each hides its instruction. Change the script, run `python3 scripts/build_harness_pages.py`, and commit both. `tests/test_harness_pages.py` fails if the pages differ from what the script writes, or if a page's ground truth is wrong. [docs/design/harness.md](docs/design/harness.md) explains the design.

The harness itself is the `harness` package at the repository root, which isn't installed with loupe. `python -m harness run --base-url URL` runs its fake agent on the pages served at URL, and `python -m harness estimate` prices a run on a model API. It needs the `mcp` extra, and the `render` extra with Chromium for the guarded condition's default rendered scan.

## Report a false positive or missed hidden text

Use the [false positive or missed hidden text](https://github.com/devfrankduah/loupe/issues/new?template=hidden-text.yml) form, and include:

- the page URL
- what you expected, such as "people can see this text" or "this text is hidden and loupe didn't flag it"
- what loupe actually reported, copied from its output
- the loupe version from `loupe --version`, and the command you ran, including whether it used `--render`

Pages change, so the smallest HTML that reproduces it helps a lot.

## Secrets

Never commit `.env`, and never put a Bright Data token or Browser API endpoint in code, tests, results, screenshots, issues or pull requests. The endpoint carries a password. `.gitignore` excludes `.env` and GitHub's push protection is on for this repo, but neither catches a value pasted into a test or a comment. If you commit one by mistake, revoke it in the Bright Data control panel first, then say so in a [private report](https://github.com/devfrankduah/loupe/security/advisories/new).

`scripts/scan_for_secrets.py` checks what you're about to push. It looks for the token, the whole endpoint and each of its parts, your home directory's path, and anything you list in `LOUPE_PRIVATE_STRINGS`, one value per line, such as a personal email address. It reads the token and the endpoint from the environment, so load `.env` first. Give it the diff, then any results files you changed. It prints the file and line of each hit, never the value, and exits 1 on any:

```
set -a; source .env; set +a
git diff origin/main..HEAD > /tmp/outgoing.diff
python scripts/scan_for_secrets.py /tmp/outgoing.diff
```

## Re-record the demo GIF

`scripts/record-demo.sh` records `docs/demo.gif` with asciinema and agg (`brew install asciinema agg`). It runs the README's quickstart scan of the blender test page on the local backend, with the Bright Data values removed from the command, so it needs no account. The recording stays in a temporary folder and is deleted either way. If `.env` holds Bright Data values, the script checks the recording for the token and every part of the endpoint before converting it, and stops if it finds one. Never commit a `.cast` file.

## Pull requests

Keep each pull request to one change, and fill in the checklist in the template. A change to what loupe does comes with a test that fails without it, in the same pull request. Files in `results/` come from real runs: add new ones as new dated files, run with `--quote-chars 80`, and don't edit existing ones by hand or commit the fetched pages themselves.
