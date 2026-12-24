# Roadmap

## New features are frozen

From 0.17.0, loupe takes no new features until the evaluation below is done. Bug fixes, security fixes, documentation and the tooling the evaluation needs still go in. A pull request that adds a feature waits, however small it is, and the issue it answers stays open.

The reason is that every check so far was measured on pages written alongside it. Before loupe grows, it needs numbers from pages it was never tuned on, a comparison with simpler defences on the same pages, and an honest count of where it fails. [LIMITATIONS.md](LIMITATIONS.md) says what's known so far.

## The evaluation

1. **Guards against a silent failure in CI.** A test that has to fail, so a run that stops collecting tests shows up, and a check that the number of tests never drops.
2. **Channels only a machine reads.** HTTP headers, meta tags, JSON-LD, comments and alt and ARIA text, reported as a category of their own, since no reader sees them by design, with canary pages and ground truths for each.
3. **What a finding is for.** Each finding labelled as worded like an instruction, a defensive notice such as a copyright line or a request not to scrape, or neither, with precision measured on ordinary pages before and after.
4. **A held-out evaluation.** Attack sets published by others and never used to tune loupe, planted in pages the way their authors describe, run at a frozen version: what the scanner finds on all of them, then a local model reading a sample raw and through loupe.
5. **Baselines on the same pages.** The page's plain `innerText`, its accessibility tree and a spotlighting prompt, against loupe.
6. **Attacks built to beat loupe.** Ten ways of writing an instruction that loupe's checks are likely to miss, each with its hypothesis written down first, and where loupe failed.
7. **What a guard costs.** About 100 ordinary pages with three questions each about what they show, answered raw and through loupe, and the words loupe took out by reason.
8. **Statistics.** Per-page results, a bootstrap over pages next to the Wilson intervals, and every table in the docs rebuilt from the results files.

The freeze lifts when those results are in the docs.

## What the evaluation has found to fix

Each of these waits for the freeze to lift. The first two came from the held-out sets, so they get measured again once fixed, as no longer held out.

- Read `data-*` attributes, hidden form fields and comments inside scripts, where [the held-out evaluation](docs/held-out.md) found injections loupe didn't flag.
- Judge fully transparent text, `font-size: 1px` and boxes with no width or height in the markup scan, as a rendered scan already does.
- Judge text under a CSS mask, a filter, a hidden back face or `-webkit-text-security` in a rendered scan, from its pixels, as text on a picture is judged now.
- Compare hidden text with the markdown by its letters as well as its words, so an order split mid-word and worded to miss the phrase list is found there and taken out.
