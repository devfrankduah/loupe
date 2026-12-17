# Baselines

A site that already has hidden text, such as image descriptions and meta tags you're happy with, fails `--fail-on hidden` on every run. A baseline records what the pages hide today, so later scans count only what's new.

## Record one

```bash
loupe baseline https://example.com/ https://example.com/pricing/ -o loupe-baseline.json
```

`loupe baseline` takes the same pages and scan options as a scan: URLs, `--urls-file`, `--html-file`, `--render`, `--backend`, `--allow-private-addresses` and the rest, and it applies the [settings file](config.md)'s ignore rules first. It prints one line, `wrote loupe-baseline.json: 12 findings on 2 pages`, and exits 0.

When a page couldn't be scanned, it writes nothing and exits 2. A baseline without that page's findings would count every one of them as new on the next run. A page whose markdown couldn't be compared still counts, since the markdown plays no part in the file.

## Check against it

```bash
loupe https://example.com/ https://example.com/pricing/ --baseline loupe-baseline.json
```

Findings the baseline already holds are left out of the verdict, the counts and the JSON's `findings`, so they can't change the exit code. Each page says how many there were: the verdict ends with `Left out: 12 pieces the baseline already holds.`, the text output has a line reading `already in the baseline`, and the JSON has `known_findings`. Anything else is new, and counts as it would without a baseline.

To accept the new findings too, record the baseline again with the same command.

## What counts as the same finding

Each finding is recorded as a fingerprint, a SHA-256 hash of its kind, such as `comment` or `label-attribute`, together with the tag of the element it's in. The hash also covers its text, with runs of whitespace made one space. Its line and its detail, such as which CSS property hid it, stay out, so an edit elsewhere on the page or to the stylesheet doesn't make an old finding look new. Change the hidden text itself and it's a new finding.

A fingerprint recorded twice covers two findings with it, so a third copy of the same hidden text is new.

Pages are matched by URL exactly as given, so `https://example.com` and `https://example.com/` are two pages. The baseline keeps each URL with its secrets replaced by `REDACTED`, as every output does, so it can be committed, and a page whose token changes between runs is still the same page. A page the baseline has no record of gets a note on stderr, and all its findings count as new.

Record the baseline with the scan you check with. A markup scan and a rendered scan find text hidden by CSS in different ways, under different kinds, so loupe says on stderr when a page was recorded with the other one, and those findings count as new. Comments, meta tags and label text are found the same way by both.

## The file

```json
{
  "loupe_baseline": 1,
  "loupe_version": "0.6.0",
  "pages": {
    "https://example.com/": {
      "scan_mode": "static",
      "findings": {
        "03321e0c1ffa5d51715558a6934d6d36bf1151e789ad546421b9a43db0957908": 1
      }
    }
  }
}
```

Each page holds its `scan_mode` and, for each fingerprint, how many findings had it. The hidden text itself is never written, so the file is safe to commit. A hidden instruction can't reach whoever reads the repository through it, and neither can it reach a coding agent working there. A hash isn't a secret, though: anyone who guesses a piece of hidden text can check whether the file holds it, which tells them no more than the public page does.

loupe refuses a file it didn't write, or one of a version it doesn't read, with exit code 2 before it fetches anything. It reads only a regular file of 64 MiB or less, room for some 900,000 findings, so a path that names a named pipe or a device, such as a link a pull request put in the baseline's place, fails at once instead of waiting or reading without end.

## In the GitHub Action

Commit the baseline to the repository, check it out in the job, and give its path as the `baseline` input:

```yaml
    steps:
      - uses: actions/checkout@v7
      # The baseline input arrived in 0.6.0.
      - uses: devfrankduah/loupe@v0.16.0
        with:
          urls: https://example.com/
          fail-on: hidden
          baseline: loupe-baseline.json
```

The step then fails only on hidden text the baseline doesn't hold. [ci.md](ci.md) has the action's other inputs, and [monitoring.md](monitoring.md) has a workflow that scans against a baseline every day and opens an issue for what's new.
