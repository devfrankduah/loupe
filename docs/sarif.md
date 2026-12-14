# SARIF output

loupe writes its results as [SARIF 2.1.0](https://docs.oasis-open.org/sarif/sarif/v2.1.0/sarif-v2.1.0.html), the format GitHub code scanning and many other tools read. `--format sarif` prints it in place of the text, and `--sarif-output PATH` writes it to a file beside the usual output:

```bash
loupe https://example.com/ --sarif-output loupe.sarif
```

The tests check every log loupe writes against the SARIF 2.1.0 schema.

## Rules

Each kind of finding, a way of hiding text, is a rule, with the kind's name as its ID: `comment`, `hidden-attribute`, `inline-style`, `stylesheet`, `aria-hidden`, `label-attribute`, `meta`, `noscript`, `fallback-content`, `svg-label`, `template`, `rendered-hidden`, `invisible-unicode` and `generated-content`. [The README describes each](https://github.com/devfrankduah/loupe#how-to-read-the-results). Every rule is listed in each log, whether or not anything matched it.

## Levels

A result's level comes from whether its text is worded like an instruction to an AI and whether it reaches the markdown an agent reads:

| | Reaches the markdown | Doesn't reach it |
| --- | --- | --- |
| Worded like an instruction | `error` | `warning` |
| Anything else | `note` | `none` |

Text the markdown wasn't compared with, because it was too short or there was no markdown, might still reach an agent, so it counts as reaching it.

## What a result holds

Its message says how the text was hidden, the element it was in, how long it is and whether it reaches the markdown, such as:

> Hidden text worded like an instruction to an AI (it matched ignore previous), hidden by display:none, in a \<div\> element, 49 characters long. It reaches the markdown an agent would read.

The hidden text itself is never written. A code scanning alert is read by people, and also by agents that work on alerts, so an instruction quoted there would reach exactly the readers loupe exists to protect. A custom element's name is the page's to choose, as in `<ignore-previous-instructions>`, so it appears only as "a custom element". To read the text itself, look at the JSON results, which quote it.

The location is the page's URL, with the line its element starts on when the markup scan found it. `partialFingerprints` holds the finding's [baseline](baselines.md) fingerprint, which code scanning uses to follow an alert from one run to the next. With `--baseline`, findings the baseline holds are left out, and each result left has `baselineState` set to `new`. Its `properties` give `instructionLike`, `instructionPhrases`, `inMarkdown`, `scanMode`, `tag`, `detail` and `textCharacters`.

A page loupe couldn't scan isn't a result. It's a notification on the run's invocation, in loupe's own words, and `executionSuccessful` is false.

## In the GitHub Action

Set `upload-sarif` to `true`, and give the job permission to write security events:

```yaml
jobs:
  loupe:
    runs-on: ubuntu-latest
    permissions:
      contents: read
      security-events: write
    steps:
      # upload-sarif arrived in 0.6.0.
      - uses: devfrankduah/loupe@v0.14.1
        with:
          urls: https://example.com/
          upload-sarif: true
```

The action writes the SARIF beside the JSON results, sets its path as the `sarif` output, and uploads it with `github/codeql-action/upload-sarif`, pinned to a commit. Each finding then shows as an alert in the repository's Security tab. Each loupe step uploads under its `artifact-name` as the category, so two steps don't replace each other's alerts. Code scanning is free on public repositories; a private one needs GitHub Advanced Security.

When loupe couldn't run, as for an input the action doesn't accept, there's no SARIF and nothing is uploaded.
