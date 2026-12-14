# Use loupe in CI

loupe is also a GitHub Action. It installs loupe from this repository at the ref you name, scans your pages, uploads the JSON results as an artifact, and fails the step according to `fail-on`. It runs on Linux and macOS runners.

## Scan your site after each deploy

This workflow runs whenever a deployment succeeds, for hosts such as Netlify and Vercel that report their deployments to GitHub. It scans the deployed site's pages and fails if any of them hides text worded like an instruction to an AI.

```yaml
name: Scan the deployed site

on:
  deployment_status:

permissions:
  contents: read

jobs:
  loupe:
    if: github.event.deployment_status.state == 'success'
    runs-on: ubuntu-latest
    timeout-minutes: 15
    steps:
      # To update, change v0.14.1 to a newer tag from https://github.com/devfrankduah/loupe/releases, or to a commit's full SHA, which can't be moved.
      - uses: devfrankduah/loupe@v0.14.1
        with:
          urls: |
            https://example.com/
            https://example.com/pricing/
            https://example.com/docs/getting-started/
          render: true
```

Replace the URLs with your own pages. A host that deploys previews to their own address puts it in `github.event.deployment_status.environment_url`, which can stand in for the first URL.

When the site is deployed by a workflow in the same repository, as GitHub Pages sites built with Actions are, start the scan when that workflow finishes instead. Deployments made with the workflow's own token don't start other workflows, so `deployment_status` may never fire:

```yaml
on:
  workflow_run:
    workflows: [Deploy]  # the name of your deploy workflow
    types: [completed]

jobs:
  loupe:
    if: github.event.workflow_run.conclusion == 'success'
```

The steps are the same as above. A site with neither can run the scan on a `schedule`.

## Scan the pages a sitemap lists

Rather than list each page, you can give the action your sitemap. loupe scans the pages it lists on its own host, up to `sitemap-limit` of them. With `html-report: true`, the artifact also holds `report.html`, a page you can open in a browser to read each finding:

```yaml
      # sitemap and html-report arrived in 0.6.0.
      - uses: devfrankduah/loupe@v0.14.1
        with:
          sitemap: https://example.com/sitemap.xml
          sitemap-limit: 200
          html-report: true
```

loupe requests one page at a time and waits as long between them as the site's robots.txt asks with `Crawl-delay`, so a long sitemap can take a while. Set the job's `timeout-minutes` to allow for it. [many-pages.md](many-pages.md#from-a-sitemap) says how loupe reads a sitemap and what it leaves out.

## Watch a site every day

[monitoring.md](monitoring.md) has a workflow to copy that scans your pages once a day against a [baseline](baselines.md) committed to the repository. When loupe finds hidden text the baseline doesn't hold, it opens an issue, or comments on the one it already opened, listing each page with its new findings but never their text.

## Inputs

| Input | Default | Meaning |
| --- | --- | --- |
| `urls` | (none) | The pages to scan, separated by spaces or new lines. Give `urls`, a `sitemap`, or both. |
| `render` | `false` | `true` loads each page in Chromium and checks what actually shows. It adds about a minute to install the browser. |
| `fail-on` | `instructions` | Which findings fail the step: `instructions` (hidden text worded like an instruction to an AI), `hidden` (any hidden text) or `never`. A page that couldn't be scanned always fails it. |
| `backend` | `auto` | `local`, `brightdata`, or `auto`, which uses Bright Data when its credentials are set and the runner otherwise. |
| `artifact-name` | `loupe-results` | The name the JSON results are uploaded under. Give each loupe step in a job its own. |
| `allow-private-addresses` | `false` | `true` lets loupe scan pages on private, loopback and other non-public addresses, such as a site the job builds and serves on `localhost`. With `false` they're refused, so a page can't send loupe to the runner's own network. |
| `baseline` | (none) | The path of a baseline file that `loupe baseline` wrote, such as `loupe-baseline.json` in the repository the job checked out. Findings it already holds don't count toward `fail-on`, so the step fails only on new ones. It has to be a regular file of 64 MiB or less, so a pull request can't make it a named pipe or a link to a device that keeps the job waiting. [baselines.md](baselines.md) says how to make one. |
| `upload-sarif` | `false` | `true` writes the results as SARIF and uploads them to GitHub code scanning, so each finding shows as an alert in the repository's Security tab. The job needs `security-events: write`. [sarif.md](sarif.md) has an example. |
| `sitemap` | (none) | The URL of a sitemap. loupe also scans the pages it lists on its own host, after any in `urls`. |
| `sitemap-limit` | `50` | The most pages to scan from the sitemap. |
| `html-report` | `false` | `true` writes the results as a self-contained HTML page too, `report.html`, uploaded in the artifact beside the JSON results. [html-report.md](html-report.md) says what it shows. |

## Outputs

| Output | Meaning |
| --- | --- |
| `exit-code` | loupe's exit code: 0 clean, 1 when a finding `fail-on` counts, 2 when a page couldn't be scanned in full. Empty when loupe didn't run, such as for an input the action doesn't accept. |
| `results` | The path of the JSON results on the runner, in the format [json.md](json.md) describes. |
| `sarif` | The path of the SARIF results on the runner, when `upload-sarif` is `true` and loupe wrote them. Empty otherwise. |
| `html` | The path of the HTML report on the runner, when `html-report` is `true` and loupe wrote it. Empty otherwise. |

To keep the job going when loupe fails the step, so a later step can read the results, add `continue-on-error: true` and an `id`, then check `steps.<id>.outputs.exit-code`.

## Sites that block bots

Sites behind bot protection turn the runner away, and those pages exit 2 as blocked. The Bright Data backend can reach them. Store the token as a repository secret and set it in the step's `env`, where loupe reads it:

```yaml
      - uses: devfrankduah/loupe@v0.14.1
        env:
          BRIGHTDATA_API_TOKEN: ${{ secrets.BRIGHTDATA_API_TOKEN }}
        with:
          urls: https://example.com/
          backend: brightdata
```

loupe never prints or saves the token, and never prints any part of a Browser API endpoint.

## Chromium's sandbox on Ubuntu runners

With `render: true`, loupe starts Chromium in its sandbox, which needs unprivileged user namespaces. GitHub's Ubuntu runners from 24.04 on, `ubuntu-latest` among them, have AppArmor settings that don't let Chromium make them, so there the sandbox doesn't start and loupe renders each page without it. The scan still runs. Its log says once that the sandbox didn't start, and each page's results carry a note saying so. A page that exploited a bug in Chromium would then run with the job's rights on the runner. To let the sandbox start, add this step before loupe's:

```yaml
      - name: Let Chromium's sandbox start
        run: sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0
```

On a runner GitHub hosts, the setting lasts until the runner is thrown away at the end of the job. On a self-hosted runner it stays until the machine restarts and holds for every program there, so weigh it as you would any change to that machine. [threat-model.md](threat-model.md) says what the sandbox protects.

## A settings file

The action runs loupe in the job's workspace. Once the job has checked out your repository with `actions/checkout`, a `loupe.toml` or `[tool.loupe]` table in `pyproject.toml` there applies its ignore rules, as [config.md](config.md) describes. The inputs above set `render`, `fail-on` and `allow-private-addresses` whatever the file says.

## What the action does

1. Checks the inputs, and stops with an error for a value it doesn't accept.
2. Sets up Python 3.13 without changing the job's own Python or `PATH`, and installs loupe into its own virtual environment from the action's checkout, so it's the ref the workflow names. loupe's dependencies, and the setuptools that builds it, come only from the locks in the action's `.github/` folder, pinned to exact versions and checked by hash, so a new release of one of them reaches your workflow only when this repository updates its lock. With `render: true` it also installs Playwright, from its own lock, and Chromium.
3. Runs `loupe --urls-file` on the URLs with `--json-output`, adding `--sitemap` for a sitemap and `--html-output` for the HTML report, and printing the usual report and summary table to the log. Text quoted from the pages can't act as a workflow command, because the runner stops reading commands while loupe runs. The job summary gets a table of each page's result and counts, and the exit code, with nothing quoted from the pages.
4. Uploads the results file as the artifact, with the HTML report when there is one, even when the scan failed the step. With `upload-sarif: true` it also uploads the SARIF to code scanning.

Every action it uses is pinned to a commit SHA with the release in a comment, so they change only when this repository updates them. Inputs reach the action's scripts only as environment variables, so nothing in a URL can run as a shell command. This repository's CI runs the action on every push against the test pages, served inside the job. One of its inputs is a URL built to run a command if that ever stopped being true, and a later job checks the artifacts the action uploaded. `tests/test_action.py` runs the action's scan step with hostile sitemaps and baselines too: ones built to run commands, read as options or reach the runner's own network, a named pipe, and a link to another file. Each fails the step at once with exit 2, runs nothing, and shows nothing of the file it names, even when a settings file in the checkout allows private addresses.
