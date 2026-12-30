# How long a scan takes

These are the times loupe takes on this repository's two test pages in each of `loupe mcp`'s scan modes, measured on one machine, the times from a sweep of 100 public pages, and the baseline later versions are held against. `scripts/benchmark.py` measures the first and the last, and measures the second on a list of pages you choose. Only the baseline's numbers are kept in a file, [results/speed-baseline.json](../results/speed-baseline.json). The rest were copied here when they were measured, and the runs' own output isn't in the repository.

## The test pages

The script serves `docs/` on 127.0.0.1 and scans [test-page](test-page/) and [animated-page](animated-page/) five times in each mode, the way `loupe mcp`'s tools do. Each time runs from the request to the result. These come from loupe 0.5.0 and Python 3.13.9 on an Apple M5 with 16 GB of memory running macOS 27.2.1, with Chromium 159 started in its sandbox, on 5 December 2026:

| Page | Scan | Rendered | Median | Fastest | Slowest |
| --- | --- | --- | ---: | ---: | ---: |
| test-page | markup | no | 5 ms | 4 ms | 54 ms |
| test-page | auto | yes | 1.57 s | 1.55 s | 1.92 s |
| test-page | render | yes | 1.56 s | 1.55 s | 1.58 s |
| animated-page | markup | no | 5 ms | 4 ms | 6 ms |
| animated-page | auto | yes | 2.48 s | 2.44 s | 2.50 s |
| animated-page | render | yes | 2.48 s | 2.45 s | 2.52 s |

The markup scan reads the HTML and its stylesheets in about 5 ms. Its slowest run is the first one on the site, which also fetched robots.txt.

A rendered scan starts Chromium for each page, which takes about 0.2 s on this machine. Most of the rest is waiting: for the page's network to go quiet, then for 250 ms after each step as loupe scrolls the page a viewport at a time, so that lazily loaded content has a chance to appear. test-page takes one step and animated-page four, which is most of the second between them.

Auto mode reads the markup first and loads the page in Chromium only when it holds something the markup alone can't judge, such as scripts or elements placed over text. Both test pages do, so auto renders them and takes as long as render, plus the markup scan's few milliseconds. On a page with nothing like that, auto costs what markup does.

## A sweep of 100 pages

On 2 December 2026, loupe 0.3.0 scanned 100 public pages one at a time from one machine, rendered, on the local backend: 25 each of blogs, documentation, news sites and shops. The list of pages isn't published, and neither is anything found on them. Each time runs from the request to the result, robots.txt included.

| Outcome | Pages | Median | 90th percentile | Slowest |
| --- | ---: | ---: | ---: | ---: |
| Scanned | 77 | 16.3 s | 69.2 s | 381.3 s |
| Turned away by the site | 15 | 1.4 s | 2.5 s | 2.6 s |
| Kept out by robots.txt | 5 | 1.6 s | 30.4 s | 30.4 s |
| Couldn't be rendered | 3 | 1.2 s | 1.3 s | 1.3 s |

Eight of the sites that turned loupe away answered with a Cloudflare challenge, and the other seven with HTTP 403 or 429. Two of the robots.txt files never answered, and loupe waited 30 s for each before treating the site as closed to it, as RFC 9309 asks. The three pages Chromium couldn't render failed on an HTTP/2 error or an HTTP 503.

The scanned pages, by kind:

| Pages | Scanned | Median | 90th percentile | Slowest |
| --- | ---: | ---: | ---: | ---: |
| Documentation | 25 of 25 | 9.3 s | 20.7 s | 36.1 s |
| Blogs | 23 of 25 | 14.2 s | 35.7 s | 69.2 s |
| News | 13 of 25 | 55.9 s | 64.5 s | 68.9 s |
| Shops | 16 of 25 | 54.1 s | 94.0 s | 381.3 s |

News sites and shops took the longest and turned loupe away the most. They had the most to download, a median of about 22 MB a page against 1 MB for documentation and 5 MB for blogs. They also had the most elements still hidden after the scroll pass, a median of about 26 and 36 against 2, and loupe brings each of those into view to check it. Of the 77 pages scanned, 13 took over a minute and one took over six minutes.

loupe has changed since 0.3.0, so these show roughly what a rendered scan of real pages costs, and later versions' own times will differ.

The "92 public pages saved in December" that other pages here count things on are copies of pages on the same list, saved on 8 December. Five of the hundred turned the request down and three failed. They're other people's pages, so the copies aren't published either. Counted again on 26 December, the largest had 10,690 elements and the deepest nested 54, they held 886 drop-down choices, the longest 7 words, and auto mode read all but 2 of them in a browser.

## Against 0.16.0

Before 0.17.0, the branch that became it was timed against 0.16.0 on 21 December 2026, with Python 3.13.9 and Chromium 159 on the same Apple M5 with 16 GB of memory, running macOS 27.3, while other programs used it too. Each scan ran on its own, the two versions taking turns at going first, and each version's times are medians. The pages were the 28 canary pages, served from this machine, and the 76 pages of the sweep above that have a saved copy, each scanned as the page at its own URL with `--html-file`. A rendered scan of a saved copy still loads the page's stylesheets, scripts and pictures from its site.

Run as `loupe --format json`, one process a scan, from start to exit:

| Pages | Scan | Runs of each | 0.16.0, all pages | 0.17.0, all pages | Slowest page | Peak memory |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 28 canary pages | markup | 3 | 6.6 s | 6.6 s | 2% slower | the same, 3% more at most |
| 28 canary pages | rendered | 3 | 50.9 s | 51.3 s | 7% slower | the same, Chromium included |
| 76 sweep pages | markup | 3 | 108.7 s | 109.1 s | 3% slower | the same, 7% more at most |
| 76 sweep pages | rendered | 1 | 1,189 s | 1,193 s | 9% slower | 1% more, 8% at most, Chromium included |

Python's start takes most of a markup scan of a small page, so `scan_html` was also timed in one process, the two versions side by side and given each page in turn. It took about 2 ms on each canary page in both, and 106.5 s for all the sweep pages in 0.16.0 against 103.0 s in 0.17.0. The four sweep pages that came out 10 to 17% slower once took within 5% of 0.16.0's time in three more rounds of nine runs each, and the memory Python traced at its peak was the same.

The rendered scans are where 0.17.0 does more. One sweep page that took 22% longer once took the same as 0.16.0 in five more runs of each. Two pages with elements fixed over their text took 0.5 s longer every time, 6.0 s against 6.6 s and 12.0 s against 12.6 s. That's the overlay check trying the text under them at nine scroll positions, with no waiting between them, and it stops at 200 texts or 3 seconds a document. No scan of either kind got more than 10% slower or took more than 10% more memory.

The work that joined 0.17.0 on 22 December, after these timings, wasn't timed against 0.16.0, since the machine didn't have the memory to spare for clean timings then. Two of its parts were timed as they landed, on the 92 pages swept, scanned from their markup. Strip's joining of hidden pieces took 0.13 seconds on its slowest page. The stylesheet check now runs to its count of matches, so the page that always stopped at 10 seconds of matching now finishes, its markup scan taking 13.3 seconds. Reading JSON-LD and headers and labelling each finding weren't timed apart.

## The baseline

On 27 December 2026, 0.17.2 and 0.18.0, as it was at commit `348f3e9c`, were measured in auto mode, the way `loupe mcp` scans, with Python 3.13.9 and Chromium 159 on the same Apple M5, running macOS 27.3.1. The 34 pages are the 28 canary pages, the two test pages and four large ones the script makes, each heavy on one part of a scan: a long article, a big stylesheet, 1,500 hidden paragraphs, and 3,000 paragraphs a script writes. Each was scanned three times and its median counts. The saved pages are 84 ordinary public ones kept in December, served from this machine with their scripts taken out and scanned once each, the two versions side by side. Eight more of the 92 kept are a site's challenge page, which loupe doesn't scan. Memory is the most loupe and its browser held at once, read ten times a second.

| Pages | Version | Opened a browser | Time, p50 | p95 | Worst | Memory, p50 | p95 | Worst |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| All 34 | 0.17.2 | 14 | 0.006 s | 2.63 s | 18.5 s | 117 MB | 532 MB | 540 MB |
| All 34 | 0.18.0 | 20 | 1.94 s | 3.40 s | 40.9 s | 342 MB | 513 MB | 526 MB |
| Those it read from markup | 0.17.2 | 0 | 0.005 s | 0.21 s | 0.25 s | 116 MB | 119 MB | 119 MB |
| Those it read from markup | 0.18.0 | 0 | 0.007 s | 0.53 s | 0.53 s | 125 MB | 131 MB | 131 MB |
| Those it opened a browser for | 0.17.2 | 14 | 1.71 s | 18.5 s | 18.5 s | 323 MB | 540 MB | 540 MB |
| Those it opened a browser for | 0.18.0 | 20 | 1.95 s | 3.40 s | 40.9 s | 347 MB | 513 MB | 526 MB |
| 84 saved pages | 0.17.2 | 77 | 7.12 s | 54.7 s | 82.4 s | 491 MB | 793 MB | 1,172 MB |
| 84 saved pages | 0.18.0 | 82 | 9.10 s | 64.0 s | 88.7 s | 573 MB | 890 MB | 1,275 MB |

0.18.0 opens a browser for 20 of the 34 pages, where 0.17.2 opened one for 14, and that's what most pages pay for: a page read from its markup takes a few milliseconds, or up to 0.53 s when it's large, and the smallest page that needs the browser takes 1.9 seconds. Real pages nearly all needed one before, 77 of the 84 against 82 now. Their median goes from 7.12 s to 9.10 s, and all of them together take 17% longer. A rendered scan looks at more than it did, and it waits for some of it: text far down a tall page, or along a box that scrolls, gets up to 20 seconds of scrolling. The page whose script writes 3,000 paragraphs is the one that shows it, at 40.9 s where 0.17.2 took 18.5 s.

Changes to how text is judged from its pixels came after those timings, so they aren't the released code's own. At commit `12b57eb4`, on 29 December, a rendered scan of each of the 92 saved pages, with the challenge pages in, took 22% longer altogether than 0.17.3's on the same machine: 8.2 s against 6.8 s on the median page, and 89.2 s against 76.7 s on the slowest. The released code will be timed after the release, and its numbers added here.

[results/speed-baseline.json](../results/speed-baseline.json) has each page's numbers for 0.18.0. A test checks that auto still opens the browser for the same 20 pages, since that decides what a scan costs and doesn't depend on the machine, and that reading the markup of all 34 stays under a minute.

## Measure them yourself

From a checkout of this repository:

```bash
pip install -e ".[render,mcp]"
python -m playwright install chromium
python scripts/benchmark.py
```

It prints the table above for your machine, with the versions it used under it. `--repeats N` runs each page N times in place of five. Times move with whatever else the machine is doing, so close what you can, and compare medians.

For a sweep of your own, list one URL a line in a file, with `#` starting a comment, and run:

```bash
python scripts/benchmark.py --urls-file pages.txt --scan render
```

It scans each page once, on public addresses only and as robots.txt allows, and prints how many pages were scanned and how long they took, by outcome, naming none of them. A page the fetch or Chromium failed on, or that robots.txt kept loupe out of, counts as not scanned, and a URL loupe won't request at all counts as refused. `--scan render` is the nearest to the sweep above, which rendered every page. `--scan auto`, the default, and `--scan markup` time the other modes.

To measure the baseline, and add up a folder of saved pages with it:

```bash
python scripts/benchmark.py --baseline speed.json --repeats 3 --saved-pages pages/
```

It writes each page's median time, its peak memory and whether auto opened the browser, and for the saved pages only what they add up to. Leave `--saved-pages` out to measure the repository's own pages alone.
