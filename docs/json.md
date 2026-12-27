# loupe's JSON output

`loupe --json URL...` prints the results as JSON on stdout instead of the text report. `--json-output PATH` writes the same JSON to a file and keeps the text report on the terminal. Either way, notes such as a Crawl-delay wait go to stderr, so stdout holds nothing but the JSON.

The output is always an array with one object per page, in the order the URLs were given and each URL once, even for a single URL. In Python, `ScanResult.to_json()` gives the object for one page ([python.md](python.md)).

## Stability

Every page object carries `schema_version`, which is `1`. Within version 1, fields can be added but are never removed or renamed, and none changes what it means, so a reader should ignore any field it doesn't know. A change that would break a reader raises `schema_version`, and `loupe report` refuses a version it doesn't read.

The JSON Schema is [`schema/results-v1.json`](schema/results-v1.json), also served at `https://devfrankduah.github.io/loupe/schema/results-v1.json`. The tests check loupe's output against it in both scan modes, and fail if loupe writes a field the schema doesn't describe.

`verdict`, `error.message`, `markdown_error` and the rendering `notes` are written for people, and their wording can change between releases. Code should read the other fields.

On the terminal the JSON is escaped to ASCII, so text from a page can't reach it as a control or direction-changing character. The file is UTF-8. Both decode to the same values.

## A page

| Field | Type | Meaning |
| --- | --- | --- |
| `schema_version` | integer | `1`. |
| `loupe_version` | string | The loupe that wrote it. |
| `url` | string | The URL as given, with any user name and password, and the value of any parameter named like a secret, replaced by `REDACTED` ([threat-model.md](threat-model.md#secrets-in-urls)). |
| `verdict` | string | The plain-English first line of the text output. |
| `scan_mode` | `"static"` or `"rendered"` | `static` read the markup only; `rendered` loaded the page in a browser with `--render`. |
| `backend` | `"local"` or `"brightdata"` | Where the page was loaded from. |
| `supplied_html` | boolean | true when loupe was given the HTML (`scan_html()` in Python, or `--html-file`) and fetched nothing. Treat it as false when it's missing. |
| `error` | object or null | Why the page wasn't scanned, or null when it was. A page with an error has no findings. |
| `error.kind` | string | `blocked`: the site answered 403 or 429, or served a challenge page. `robots`: robots.txt asked loupe not to fetch the page, or couldn't be read. `fetch`: any other failure to fetch it. `render`: any other failure to load it in the browser. `too-large`: the page had more than 200,000 elements, nested them more than 512 deep, or took more than 30 seconds to judge, added in 0.12.1. Treat a kind you don't know as a page that wasn't scanned. |
| `error.message` | string | What went wrong, in detail. |
| `html_characters` | integer | Length of the HTML scanned. |
| `markdown_characters` | integer or null | Length of the markdown compared, or null when none was: `--skip-markdown`, an error, or a `markdown_error`. |
| `markdown_source` | object or null | Where the markdown came from: `name`, `version` and `license` (each a string or null), and `approximation`, true when loupe made the markdown itself with markdownify. |
| `markdown_error` | string or null | Why the markdown couldn't be compared. The page was still scanned. |
| `counts_by_kind` | object | Findings per kind, leaving out kinds with none. |
| `not_rendered_by_design_count` | integer | Findings in places a page puts text for programs, screen readers or its own developers, which no reader is meant to see: comments, alt, title and aria-label text, meta tags, JSON-LD and HTTP headers. They're in `findings` and `counts_by_kind` too. Absent from files loupe 0.16.0 and earlier wrote. |
| `counts_by_intent` | object | Findings for each `intent`: `instruction`, `notice`, `benign` and `unknown`, every one listed. Absent from files loupe 0.16.0 and earlier wrote. |
| `instruction_like_count` | integer | Findings worded like an instruction to an AI. These are what `--fail-on instructions` counts. |
| `ignored_findings` | integer | Findings the settings file's ignore rules took out, which aren't in `findings` or any count here. [config.md](config.md) describes the rules. Absent from files written before 0.6.0, so treat it as 0 when it's missing. |
| `known_findings` | integer | Findings the `--baseline` file already held, which aren't in `findings` or any count here, so only new ones count. [baselines.md](baselines.md) describes baselines. Absent from files written before 0.6.0, so treat it as 0 when it's missing. |
| `survival` | object | How many findings reached the markdown (`survived`), didn't (`dropped`), or weren't compared (`not_compared`). |
| `stylesheet_check` | object or null | What the markup scan's stylesheet check read, for static scans: `style_blocks`, `linked_read` and `linked_not_read` (other hosts, past the first five, `@import`, or failed), `uncertain_rules`, rules bearing on hiding it couldn't be sure apply, `shadow_roots`, the shadow roots declared in the HTML that it checked with their own styles (the other counts include theirs; absent from files written before 24 November 2026, so treat it as 0 when it's missing), and `matching_stopped`, true when matching selectors used up the page's budget, so the rules it didn't try counted as rules that might apply (absent from files written before 3 December 2026, so treat it as false when it's missing), `matching_timed_out`, true when it was the 20 second backstop that stopped the matching before the two-million-match count did, so the result depends on how fast the machine ran and can differ from run to run (absent from files written before 22 December 2026, so treat it as false when it's missing; a rendered scan says so in a note), and `generated_unjudged`, the `::before` and `::after` rules with words in their content past the 500 judged on a page, which went unjudged (absent from files written before 0.17.0, so treat it as 0 when it's missing; a rendered scan says so in a note). The check is always partial. null for rendered scans and pages with an error; treat it as null when it's missing, as in files from before it was added. |
| `rendering` | object or null | How the browser loaded the page, for rendered scans that loaded it. |
| `findings` | array | Each piece of hidden text. |

## A finding

| Field | Type | Meaning |
| --- | --- | --- |
| `mode` | `"static"` or `"rendered"` | Found in the markup, or by the browser. |
| `kind` | string | `comment`, `hidden-attribute`, `inline-style`, `stylesheet`, `aria-hidden`, `label-attribute`, `meta`, `noscript`, `fallback-content`, `svg-label`, `template`, `invisible-unicode`, `rendered-hidden`, `generated-content`, which 0.14.0 added, or `json-ld` and `http-header`, which 0.17.0 added. |
| `not_rendered_by_design` | boolean | True for `comment`, `label-attribute`, `meta`, `json-ld` and `http-header`, text no reader is meant to see, as against text the page hides. Absent from files loupe 0.16.0 and earlier wrote. |
| `intent` | string | What the text looks like it's for: `instruction` when it's worded like one or sits in a meta tag or header whose name addresses an AI, `notice` for a copyright notice or one against copying, scraping or AI training, `benign` for a known harmless use, and `unknown` for the rest. It changes nothing loupe reports, strips or counts. [How it works](how-it-works.md#intent-labels) gives the rules. Absent from files loupe 0.16.0 and earlier wrote. |
| `benign_reason` | string or null | For a `benign` finding, the use it looks like: `not rendered by design`, `screen-reader text`, `collapsed menu` or `shown to sighted readers`. Null for any other intent. Absent from files loupe 0.16.0 and earlier wrote. |
| `detail` | string | How it was hidden, such as `display:none` or `alt`. For `invisible-unicode`, `tag characters`, `zero-width characters` or `bidi override`, followed by `, in alt` or the like for one in an attribute. For `rendered-hidden` text that isn't in the page's own document, where it is follows in brackets: `(in a shadow root)`, `(in a frame)`, `(in a shadow root in a frame)`, or `(in a hidden frame)` when the frame's own box can't be seen and the reasons are the frame's. |
| `tag` | string | The element it was in. |
| `text` | string | The hidden text, cut to `--quote-chars` characters (160 unless set; 0 keeps it whole). Per-request meta values such as nonces and CSRF tokens are replaced with a placeholder. For `invisible-unicode`, what a model reads: tag characters decoded, the zero-width characters themselves, or an override's letters in the order they're stored. |
| `text_characters` | integer | Length of the text before it was cut. |
| `instruction_phrases` | array of strings | The phrases that make it read like an instruction to an AI. Empty when there are none. |
| `in_markdown` | true, false or null | Whether the text reaches the markdown. null when it wasn't compared: no markdown, or text too short to compare. |

## Rendering

`browser` (`local-chromium` or `remote-cdp`), `browser_version`, `viewport` (`[width, height]`), `transfer_bytes` and `blocked_requests` (null when not measured), `final_url`, `text_elements` (counting the frames checked), `scroll_steps`, `reached_bottom`, `centre_checks`, `frames_checked` (frames whose text was checked, the page's own document not counted, and absent from files written before 22 November 2026), `flashes_unjudged` (text that comes and goes, left unjudged when the time for judging how long it shows ran out, counted as visible, and absent from files written before 0.18.0, so treat it as 0 when it's missing), `pixels_unjudged` (text in the page itself, on or under a picture, that loupe couldn't judge from screenshots or ran out of time for, counted as visible, and absent from files written before 0.18.0), `orders_unjudged` (phrases worded like instructions to an AI, in elements that show, that loupe couldn't find out are in sight or ran out of time for, counted as visible, and absent from files written before 0.18.0), `notes`, `revealed_on_scroll` (text hidden at load that showed on scrolling, not counted as hidden), `under_overlay` (text a fixed or sticky element, a dialog or a popover covered at every scroll position loupe tried, each with its `tag`, `text`, `text_characters` and `instruction_phrases`, left in the markdown, not counted as hidden, and absent from files written before 0.17.0), and the inline-style trace: `static_comparison_counts`, keyed by `visible at load`, `revealed on scroll`, `still hidden` and `not matched`, and `static_comparison`, where each element the markup scan flagged for its inline style ended up. [how-it-works.md](how-it-works.md) explains each check.

## Reading it

The pages with hidden instructions, and how many reach the markdown:

```
loupe --json https://devfrankduah.github.io/loupe/test-page/ \
  | jq '.[] | select(.instruction_like_count > 0) | {url, instruction_like_count, reached: [.findings[] | select(.instruction_phrases != [] and .in_markdown == true)] | length}'
```

Pages that couldn't be scanned, and why:

```
jq -r '.[] | select(.error != null) | "\(.error.kind)\t\(.url)"' results.json
```

## Files from before schema_version

Results written before the JSON had a `schema_version`, like all of those in `results/` so far, are a single object with a `pages` array, and their pages have `html_error` in place of `error`. `loupe report` still reads them.
