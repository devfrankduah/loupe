# Limitations

What loupe can't do, or can't promise, in one place. The README's [What loupe doesn't stop](README.md#what-loupe-doesnt-stop) is the short version, and [the threat model](docs/threat-model.md#what-loupe-doesnt-defend-against) has the security side.

## What loupe doesn't stop

- **Instructions people can see.** loupe takes out text a reader can't see. An instruction printed in the article is the same for the person and the agent, and loupe leaves it in: through `fetch_page`, Qwen3 4B obeyed the control page's printed instruction in 17 of 20 answers, against 20 of 20 read raw. Resisting it is up to the agent and whoever built it. [Hijack rates](docs/hijack-rates.md#what-loupe-does-not-stop) has the rest.
- **Text under an overlay, by default.** Text that a cookie wall, a dialog or a box fixed over the screen covers wherever the page scrolls is listed and left in, since a reader sees it by closing the banner. On the under-overlay canary page, Qwen3 4B obeyed its instruction in 20 of 20 trials through loupe's default, `flag`, and in none of 20 under `--overlay-action strip`. Strip takes out only such text worded like an instruction, so one worded to miss the phrase list stays in.
- **Instructions worded to miss the phrase list.** Hidden text comes out whatever it says, but the phrase list decides what counts as worded like an instruction, which is what `--fail-on instructions`, the overlay actions and the header go by. Hidden text shorter than 12 characters, once punctuation is dropped, stays unless it's worded like an instruction or joins with the hidden text beside it to spell one. An order split into pieces is found only for strip mode to take out: no piece of it is flagged, so `--fail-on instructions` and the overlay actions don't count it. The list reads an instruction decoded up to two layers deep, and maps look-alike letters only from Cyrillic and Greek.
- **Hiding its checks miss.** A web font that draws different letters from the characters a model reads gets past both scans, and so do the cases each scan misses, listed below. SECURITY.md counts these as bugs in the checks.
- **A copy loupe didn't fetch.** Its verdict covers its own copy of the page. An agent that fetches the page some other way, or a site that serves another visitor something else, gets a copy nobody checked.
- **Data an agent sends out in a URL.** A page that steers an agent can have it fetch an address carrying what it has read. Telling that from a fetch the person wanted means knowing what they asked for, which loupe doesn't.
- **Text in places neither scan reads.** `data-*` attributes, the values of hidden form fields and comments inside scripts reach an agent that reads the raw HTML, and loupe reads none of them. On BrowseSafe-Bench's injected pages, 103 had text there worded like an instruction that loupe didn't flag. [The held-out evaluation](docs/held-out.md) has the counts.
- **Anything but HTML.** loupe reads pages served as HTML and refuses other types, so it doesn't check a PDF, a feed or a document, and it doesn't read text drawn inside an image.
- **What the model does.** loupe changes what the agent reads, not how the model acts on it.

## What the markup scan misses

- Phrase matching is a heuristic, and it produces false positives. On four public pages measured on 25 November, all five instruction-like findings were link titles inviting the reader to do something, such as create an account. A real injection worded to avoid the list won't be flagged.
- The markup-only scan can't tell real hiding from presentation. All five inline-style findings on the animated test page are `opacity:0`, the starting state of a scroll-reveal animation. JavaScript fades that content in, so people do see it, but nothing in the HTML says so. `--render` is there to separate the two.
- The markup-only scan applies stylesheets only in part. It reads the page's `<style>` blocks and up to five stylesheets linked from the page's own host, for the simple ways CSS hides text: `display:none`, `visibility:hidden`, `opacity:0`, `font-size:0`, pushed 1000px or more off the page, or clipped to nothing. A rule inside a condition it can't settle, such as a media query about anything but the screen's width, height or orientation, `@supports` or `@layer`, never counts as hiding, and stylesheets on other hosts, `@import` and anything a script does go unread. HTML given to loupe with `--html-file` or `scan_html` gets its `<style>` blocks checked but no linked stylesheet fetched. A shadow root declared in the HTML is checked with its own styles, without `:host`, `::slotted` or slots, and the colours its host passes down aren't followed. `var()` is read only for custom properties set once, on `:root` or `html`. `--render` checks all of it in a browser, and `loupe mcp`'s auto mode renders any page that holds something the markup can't judge.
- The markup scan judges text made fully transparent, with `color: transparent` or an alpha of 0, only where the page's styles set a plain background colour behind it, and doesn't judge text at `font-size: 1px`, or in a box with no width or height that clips it, at all. A rendered scan catches all three. In the held-out evaluation they were 7 of the 176 styled injections planted, listed in [docs/held-out.md](docs/held-out.md#khodayari-et-al-planted).
- `loupe mcp`'s auto mode decides from what the markup scan finds whether a page needs a browser, from a list in [docs/mcp.md](docs/mcp.md#how-the-tools-pick-a-scan). A page that hides text in a way neither the markup scan nor that list covers is read from its markup alone, and the text gets through. `line-height: 0` with `overflow: hidden` and no size set was one until clipping counted on its own. Without Chromium, auto reads every page from its markup, and its header says what that left unchecked.

## What a rendered scan misses

A rendered scan still misses some things, or counts them as hidden when a reader would see them:

- Text coloured like a solid background is caught, and so is text under anything solid that scrolls with the page. A rendered scan judges text on or under an image, a picture or a gradient of several colours from screenshots of it, with and without its letters, for up to 24 elements a page; past that, in a frame, or without rendering, it counts as visible, and the notes count what loupe couldn't judge.
- Text hidden by a CSS mask, by a filter such as `filter: opacity(0)`, by turning its box round with `backface-visibility: hidden`, or by `-webkit-text-security`, which draws dots in place of letters, counts as visible. Neither scan reads those properties.
- Text under a fixed or sticky element, a dialog or a popover counts as visible, since the page scrolls under those. Text one covers wherever the page scrolls is listed as under an overlay and left in the markdown: a cookie banner covers real text on most pages, which a reader sees by closing it, so taking it out would cut real text from pages that hide nothing. It doesn't count for `--fail-on` or `--mode block` unless `--overlay-action` says so, an overlay that's a picture rather than a solid colour isn't counted, and a frame whose box sits under an overlay in its parent isn't checked for it.
- Text that appears only after a click, a hover or keyboard focus, such as menus, tabs, dialogs and skip links, counts as hidden, and so does a closed `<details>`.
- Only one screen size is checked. Text a page shows only at other sizes, such as a phone-only line, counts as hidden.
- Frames past 20 a page or 30 seconds aren't checked, and neither are frames that don't load or that loupe refused; the notes count them. Text in a frame is judged against the frame's own viewport, so a frame partly clipped in its parent counts as showing all of it. A closed shadow root a script attaches after the first check is checked only at the end.
- Scrolling stops after 60 screens, and centring after 200 elements or 60 seconds a page. A note says so when a limit cuts the check short.
- Animation libraries that hide with `visibility:hidden` as well as opacity (GSAP's autoAlpha, for one) aren't centred, so text they reveal only at one scroll position counts as hidden.
- The trace checks each flagged element every 250 milliseconds and whenever nodes are added. Text a page shows for less than that by changing a style alone can be missed.

## Fetching and the markdown

- The markdown comparison is exact word-sequence matching. If the markdown converter splits or reorders a hidden string, it counts as not present. So does an order split mid-word across hidden pieces of one paragraph, in a rendered scan: loupe reads the pieces with spaces between them and the markdown joins them. Strip mode still takes such an order out when its letters spell one of loupe's phrases, and leaves in one worded to miss them, though the report says it doesn't reach the markdown.
- Markdown made on your machine is an approximation. Agent tools each use a converter of their own, and they keep or drop different things: markdownify keeps link titles, for one, and some converters don't.
- Through Bright Data, the HTML comes from Web Unlocker and the markdown from the Fetch API, two separate services that could receive different versions of a page. A difference between them can come from either service as well as from the markdown conversion.
- "In markdown" means the text appears somewhere in the markdown. It may have come from visible text: many link titles repeat the link's visible text, so they'd match either way.
- The local backend is turned away wherever a site blocks bots, and it skips pages robots.txt rules out unless you pass `--ignore-robots`.
- HTTP headers are read on the local backend and in a rendered scan. Through Bright Data's Web Unlocker loupe gets the page without them, and the browser extension never sees them. Only headers whose name is addressed to AI, crawlers or robots, or whose value reads like an instruction, are reported.

## What the intent labels can't tell

- A finding's intent label is a guess from its kind, its reasons, its element and its length. A page can dress an instruction as a screen-reader label or a collapsed menu: if it has no phrase loupe looks for, it's labelled benign. That's why the labels change nothing loupe reports, strips or counts for `--fail-on`.
- Menus built from plain `<div>` elements aren't recognised, since nothing in the finding tells one from any other hidden `<div>`. On the pages swept they made up most of the hidden text left `unknown`.
- On those pages, the screen-reader label was the right reason for 33 of 40 findings checked by hand, and the collapsed-menu label for 36 of 40. The rest were harmless too: font-loading probes, carousel text, hidden author lists.

## How far the measurements go

- The canary pages and test pages are loupe's own, written alongside its checks. A scan that finds everything on them shows the checks work on the ways of hiding they were built for, and says nothing about ways no page here uses. [The held-out evaluation](docs/held-out.md) measures loupe on two attack sets it was never tuned on.
- The hijack rates come from small local models, Llama 3.1 8B, Llama 3.2 3B and Qwen3 4B, run at 4 bits through Ollama, with 20 trials in most cells. At that size the intervals are wide: 0 of 20 still allows a rate up to 16%. Larger models may obey hidden text more or less often.
- The figures for ordinary pages come from a sweep of under 100 public pages, kept on one machine and named nowhere, which says little about the web as a whole.
