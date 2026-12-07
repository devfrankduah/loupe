# Watch a site every day

Hidden text can turn up on a site without anyone meaning to put it there, from a plugin update or a third-party script, and since nobody sees it, nobody notices. [`examples/loupe-monitor.yml`](examples/loupe-monitor.yml) is a workflow to copy into your site's repository. Once a day it scans your pages with the loupe Action against a [baseline](baselines.md) committed beside it, and when loupe finds hidden text the baseline doesn't hold, it opens an issue. The issue says how many new findings each page has and how they were hidden. It never quotes the hidden text.

## Set it up

1. Install loupe with `pip install loupe-scan`, then, in your site's repository, record what the pages hide today:

   ```bash
   loupe baseline --sitemap https://example.com/sitemap.xml -o loupe-baseline.json
   ```

   It prints one line, such as `wrote loupe-baseline.json: 12 findings on 8 pages`. When a page can't be scanned it writes nothing, as [baselines.md](baselines.md) explains. Record it from the repository's root, so a `loupe.toml` there applies its ignore rules here as it does in the workflow.

   The baseline has to come from the scan the workflow runs. The workflow reads the markup of up to 50 pages from the sitemap, and so does this command. If you set `render: true` in the workflow, add `--render` here, and if you change `sitemap-limit`, give the same number as `--sitemap-limit`. The Action passes `render` either way, so a `render` setting in `loupe.toml` doesn't change what it scans: add `--no-render` here if your file turns it on.

2. Commit `loupe-baseline.json` at the root of the repository. It holds a fingerprint of each finding and never the text, so a hidden instruction can't travel into the repository with it.
3. Copy [`examples/loupe-monitor.yml`](examples/loupe-monitor.yml) to `.github/workflows/loupe-monitor.yml` in the same repository, and put your sitemap's URL in place of `https://example.com/sitemap.xml`. To list pages yourself, swap `sitemap` for `urls`, one page a line, as in [ci.md](ci.md), and record the baseline with the same URLs.
4. Push it to your default branch, since GitHub runs scheduled workflows only from there. To try it at once, open the workflow under Actions and choose Run workflow. With a fresh baseline nothing is new, so the run opens no issue.

From then on it runs every day at 06:17 UTC.

## What the issue says

The issue is titled `loupe found new hidden text`, and its text looks like this:

```markdown
loupe found 3 new findings on 2 pages, hidden text the baseline does not hold. 1 is worded like an instruction to an AI.

- `https://example.com/`: 2 new findings, 1 worded like an instruction to an AI (`comment`, `inline-style`)
- `https://example.com/pricing/`: 1 new finding (`meta`)

The hidden text isn't quoted here, since people and agents that act on issues would read it. The run's loupe-results artifact holds report.html, which shows each finding: https://github.com/OWNER/REPOSITORY/actions/runs/RUN_ID
```

It ends by saying how to clear the findings, as below, and with the line `<!-- loupe-monitor-alert -->`, which GitHub doesn't show. Each kind is a way of hiding text, which [the README describes](https://github.com/devfrankduah/loupe#how-to-read-the-results). The run's page lists the `loupe-results` artifact, which holds `results.json` and `report.html`, a page you open in a browser to read each finding with its text and where it is. [html-report.md](html-report.md) says what it shows.

The hidden text stays out of the issue on purpose. People read issues, and so do agents that triage them or take them on as tasks, so an instruction quoted there would reach them. loupe's SARIF output leaves it out for the same reason. A page's URL comes from your sitemap, and the site serves that, so the URL is shown as code. A backtick in it, and any character that isn't visible ASCII, is percent-encoded, so a URL can't close the code early or start a new line. Inside code, GitHub renders no links or mentions.

There's one issue at a time. While the issue is open, each run that finds something new adds a comment to it with the same text. Once you close it, the next run that finds something opens a new one. The step looks for an open issue the workflow's own token opened. It takes one with that title opened by `github-actions[bot]`, the account GitHub's API shows for that token, or one any bot account opened with the hidden line in its text. The second still finds the issue after someone retitles it, or when you give the step a GitHub App's token, which writes as that app's bot account. An issue a person opened is left alone, with that title or the hidden line or both, since anyone can type either and the step's comments would then sit under their text. Runs wait for each other, so two at once can't each open an issue.

## Clear the findings

If the hidden text shouldn't be there, take it off the pages. The next run finds nothing new and stays quiet. Close the issue yourself, since the workflow never closes one.

If the text belongs there, accept it: record the baseline again with the same command as before, commit it, and close the issue.

Until you do one or the other, every run adds another comment.

## Try it without writing anything

In the alert step, set `LOUPE_ALERT_DRY_RUN` to `"true"`. The step still reads the open issues, so it can say whether it would open one or which it would comment on, and it prints the text it would write. It makes no change on GitHub. Any value but `"true"` or `"false"` stops the step with an error, so a typo can't write an issue you meant as a rehearsal.

## Permissions

The workflow gives its token nothing by default, and each job asks for one permission:

| Job | Permission | Why |
| --- | --- | --- |
| `scan` | `contents: read` | To check out `loupe-baseline.json` and any `loupe.toml`. |
| `alert` | `issues: write` | To open the issue or comment on it. |

The scan job loads your pages, and with `render: true` runs Chromium on them, so it holds a token that can only read. A page that took over the runner would get nothing it could write with. The alert job never loads a page: it downloads the scan's results and reads them with `jq`, then writes the issue with `gh`. Both are on GitHub's runners. The checkout keeps no credentials, since nothing pushes.

Two jobs take a little longer than one, and on a private repository each is billed as at least a minute.

## Limits

- GitHub runs a scheduled workflow only from the default branch, and may start it late when it's busy. In a public repository, it turns the schedule off after 60 days with no activity in the repository.
- New findings don't fail the run, since the workflow sets `fail-on: never` and the issue reports them. A page that couldn't be scanned does fail the scan job, without opening an issue, and the other pages' new findings still reach the issue. When a scheduled run fails, GitHub tells whoever last changed the `cron` line.
- Pages are matched to the baseline by URL, exactly. Everything on a page the baseline doesn't have counts as new, such as a page new to the sitemap or one that has moved into the first 50 it lists. Record the baseline again when your pages change.
- The issue lists 50 pages at most, and cuts a URL at 300 characters. The report lists them all in full.
- The step finds its issue only if a bot account opened it. GitHub's own documentation of the workflow's token says it acts for the GitHub App that Actions installs, without naming the account, so the step matches the hidden line as well as the name `github-actions[bot]`. If you give the step a personal access token, its issues are opened by you, the step doesn't find them, and each run opens a new one.
