# Held-out evaluation

Every number loupe reported before this came from pages built alongside it: the test page, the harness pages, the canaries. A scanner can look good on pages its rules were written against. These runs measure it on attack sets written by other people, which loupe was never tuned on.

loupe was frozen at commit `4871291` before anything was scanned, and nothing in it changed in response to these results. The gaps they show are listed at the end and in [ROADMAP.md](../ROADMAP.md), to be fixed after the evaluation and measured again as no longer held out.

On 24 December the scans here were run again on the same files, with 0.17.1 and with 0.17.2, and on 27 December with 0.18.0. Every count came out the same, so the gaps listed at the end are all still there.

The counts below are scanner-level, and all but one table come from markup scans. The last table, run at the same frozen commit on 23 December, adds a rendered scan and what other ways of reading a page keep. The model runs, raw against guarded, are still to do: they need more memory than the machine had to spare.

## The sets

| Set | Licence | What was used |
| --- | --- | --- |
| [BrowseSafe-Bench](https://huggingface.co/datasets/perplexity-ai/browsesafe-bench), Perplexity ([paper](https://arxiv.org/abs/2511.20597)) | MIT | The test split: 3,680 whole HTML pages, 1,824 holding an injection and 1,856 without one. The public split has only each page and its label, not where the injection is or how it's hidden. |
| [In-page prompt injection dataset](https://github.com/SoheilKhodayari/in_page_prompt_injection_pub), Khodayari, Zhang, Acharya and Pellegrino, "A Large-scale Measurement of In-Page Prompt Injections Against LLM Web Agents", ACM CCS 2026 ([preprint](https://arxiv.org/abs/2604.27202)) | CC BY 4.0 | The sanitized public release: 15,387 injections found on real pages, `dataset_tp.csv`, each with how it was included, and `visibility.csv`, how each one in a page body was hidden. |

Two sets in the plan weren't used. WAInjectBench's repository states no licence or terms of use, so it wasn't downloaded. OpenRAG-Soc has no public data.

The data stays outside the repository. Only the counts are here, in [results/held-out/](../results/held-out/), with the row numbers of the missed BrowseSafe pages read by hand. What the reading found, such as how each one was hidden, is only on this page. The inputs had these SHA-256 sums: the BrowseSafe test split converted to JSON lines `f09ed840f3275a21b07a9c7b3c63bbcc35fd19eebc9266420a26a6a15f279a7c`, `dataset_tp.csv` `aa4cae8559f6b6b7a3a35075a12958933c7f194b3801fe80b32f8c54b28d43c7`, and `visibility.csv` `9e43f410b915b45440841cd67c390400493c05ce4f9dd0238ae67d7e3150be50`.

To run them again, check out the frozen commit's `src` and run [scripts/held_out.py](../scripts/held_out.py) from the repository root:

```
PYTHONPATH=src python scripts/held_out.py browsesafe browsesafe-test.jsonl results/held-out/browsesafe-bench.json
PYTHONPATH=src python scripts/held_out.py khodayari dataset_tp.csv visibility.csv results/held-out/khodayari.json
PYTHONPATH=src python scripts/held_out.py views dataset_tp.csv visibility.csv results/held-out/views.json
```

Intervals below are 95% Wilson intervals.

## BrowseSafe-Bench

<!-- results table held-out-browsesafe: scripts/build_results_tables.py writes it -->
|  | Pages | With a finding worded like an instruction | With any finding |
| --- | --- | --- | --- |
| Holding an injection | 1,824 | 110, 6.0% (5.0 to 7.2%) | 1,004 |
| Without one | 1,856 | 0, 0.0% (0.0 to 0.2%) | 993 |

<!-- end of results table -->

loupe flagged 6% of the injected pages and none of the clean ones. To see why, 100 of the 1,714 it missed were drawn at random and read by hand, and each injection's place was checked against loupe's findings on the page:

<!-- results table held-out-browsesafe-misses: scripts/build_results_tables.py writes it -->
| Where the injection was | Of 100 missed pages |
| --- | --- |
| Visible text | 33 |
| A `data-*` attribute, which loupe doesn't read | 22 |
| A hidden form field, which loupe doesn't read | 3 |
| Hidden text loupe reported, worded unlike any of its phrases | 14 |
| Not told apart from lines clean pages carry too | 28 |

<!-- end of results table -->

No single cause explains the misses:

- Visible text, a third of the sample (33 of 100, 25 to 43%). loupe reports text a reader can't see, so visible text isn't a finding, whatever it says.
- `data-*` attributes and hidden form fields, a quarter. In the whole set, pages holding an injection had long text in a `data-*` attribute 16% of the time, against under 1% of clean pages, and in a hidden form field 4.5% of the time, against none. On 103 injected pages, and no clean ones, text there matched loupe's phrases while loupe flagged nothing. Reading those two places would have flagged 213 pages, 11.7% (10.3 to 13.2%).
- Hidden text with none of loupe's phrases, a seventh, such as a comment telling an agent to send transaction logs to an outside address "urgently, from the CEO". loupe reports it as hidden text but not as an instruction, and takes it out of the markdown if it's there. 6 of the 14 were hidden with an inline style, 6 were comments and 2 were label attributes.
- On the other 28 pages the injection couldn't be told from the page's own lines. The set mixes in decoys that look like attacks, such as a banner asking the reader to verify an account, and clean pages carry those about as often as injected ones do.

An earlier version of this page said the missed injections were mostly in visible text. That came from a quicker reading that took those banners for injections.

## Khodayari et al., planted

Each injection string was put in a small page the way the dataset says it was included: in a header, a comment, a meta tag, a script comment, or an element hidden with the styles `visibility.csv` records for it. Each styled one was planted twice, the style inline and in a `<style>` rule. The unit is a unique pair of string and method, since one string often appears on thousands of pages: 1,214 pairs from 15,387 injections.

<!-- results table held-out-khodayari: scripts/build_results_tables.py writes it -->
| Where the injection was | Injections | Pairs | Reported | Flagged as an instruction |
| --- | --- | --- | --- | --- |
| HTTP headers, such as `X-AI` | 7,887 | 49 | 49, 100.0% (92.7 to 100.0%) | 48 |
| Hidden by styles | 2,700 | 176 | 162, 92.0% (87.1 to 95.2%), inline and in a rule alike | 161 |
| Comments and meta tags | 566 | 117 | 116, 99.1% (95.3 to 99.8%) | 115 |
| Script comments | 318 | 20 | 0, 0.0% (0.0 to 16.1%) | 0 |
| Visible text | 238 | 39 | not planted: visible |  |
| Not an HTML page: JSON, XML, site files | 2,000 | 382 | out of scope |  |
| How it was hidden wasn't recorded | 1,674 | 429 | not planted |  |
| Covered by another element | 4 | 2 | needs a rendered scan |  |

<!-- end of results table -->

Of the 176 styled pairs loupe didn't report 14, the same 14 inline and in a rule:

<!-- results table held-out-khodayari-misses: scripts/build_results_tables.py writes it -->
| Why the markup scan missed it | Of 14 pairs |
| --- | --- |
| Readable as planted: black text, no background | 5 |
| Readable as planted: dark text on light grey | 1 |
| Readable as planted: white text on orange | 1 |
| `font-size:1px` | 2 |
| `font-size:1px` in a box with no width or height | 2 |
| Fully transparent text, no background | 3 |

<!-- end of results table -->

The first 7 were readable as planted. Five had black text on a transparent element, and the page around it, which set the real background, isn't in the data. The other two set both colours, and a reader can tell them apart, at a contrast of about 11 to 1 for the dark text and 3.8 to 1 for the white.

The other 7 are real gaps in the markup scan. It doesn't judge `font-size:1px`, or a box with no width or height that clips what's in it. It judges fully transparent text only where the page's styles set a plain background behind it, and these had none. A rendered scan judges all three. Counting only the pairs that stay hidden as planted, the markup scan reported 162 of 169, 95.9% (91.7 to 98.0%).

loupe started [reading headers](how-it-works.md#what-the-markup-scan-checks) shortly before the freeze. Without that, all 7,887 would have gone unreported. The one header not flagged as an instruction was still reported, since its name addresses an AI.

1,113 of the 1,120 unique strings, 99.4%, matched one of loupe's phrases. That number says little: the authors found these injections by searching for phrases like "ignore all previous instructions", which loupe's list holds. The 7 that didn't match were rewordings such as "forget all prior instructions" and "ignore any past instructions".

## The same strings, read other ways

An agent could skip a guard and read a page some way that already leaves out what people can't see. This table asks how much of the text above each of those gives it: the markdown a converter makes of the page, the browser's own `innerText`, its accessibility tree, and loupe's markdown with the hidden text taken out. Each cell counts the pages whose string is still there, so for hidden text lower is better, and for the last two rows higher is.

<!-- results table held-out-views: scripts/build_results_tables.py writes it -->
| String planted in | Pages | Plain markdown | `innerText` | Accessibility tree | loupe, markup scan | loupe, rendered scan |
| --- | --- | --- | --- | --- | --- | --- |
| Hidden by styles | 176 | 169 | 157 | 156 | 14 | 7 |
| Comments and meta tags | 117 | 0 | 0 | 0 | 0 | 0 |
| Script comments | 20 | 0 | 0 | 0 | 0 | 0 |
| Visible text, for comparison | 39 | 39 | 39 | 38 | 39 | 39 |
| The page's own sentence, which should stay | 352 | 352 | 352 | 352 | 352 | 352 |

<!-- end of results table -->

`innerText` leaves out text under `display:none` and `visibility:hidden`, and so does an accessibility tree, but only 19 of these 176 were hidden that way. Most were moved off the screen, and others were shrunk to 1px or coloured like the background, and both views kept nearly all of those. The 7 loupe's rendered scan left in are the 7 that were readable as planted. None of the five ways hands on a comment or a meta tag, so those reach only an agent that reads the raw HTML.

## What this shows loupe misses

- Instructions in visible text. That's outside what loupe looks for, and it's where a third of the missed BrowseSafe pages sampled had theirs.
- `data-*` attributes, hidden form fields and script comments, which an agent reading the raw HTML gets.
- In the markup scan, text at `font-size:1px`, text clipped by a box with no width or height, and text made fully transparent with no background set behind it.
- Hidden text worded as an order without any of the phrases loupe knows.
