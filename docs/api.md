# API reference

Every public name in `loupe_scan`, as `from loupe_scan import ...` gives it. [python.md](python.md) shows how to use them, with examples. This page is made from their docstrings and the comments on their fields by `scripts/build_api_reference.py`, so change those and run it, rather than editing the page.

## Functions

### `scan(url: str, *, render: bool = False, backend: Backend | BackendName | None = None, markdown: bool = True, respect_robots: bool = True, allow_private: bool = False) -> ScanResult`

Scan one page. For several, use a Scanner, which reads each site's robots.txt once and keeps its Crawl-delay.

render loads the page in Chromium (it needs the render extra and
playwright install chromium). markdown compares the hidden text with a
markdown version of the page. respect_robots obeys robots.txt on the
local backend; turn it off only for pages you own or may scan.
allow_private lets loupe fetch a page on a private, loopback or other
non-public address, such as your own site served on this machine.

Raises ScanError when the page couldn't be scanned (blocked, kept out by
robots.txt, or not fetched or loaded) and SetupError when loupe can't
scan at all.

### `scan_html(html: str, url: str, *, render: bool = False, markdown: bool = True, allow_private: bool = False) -> ScanResult`

Scan HTML you already have, as the page at url, without fetching anything.

Scan the HTML you're about to hand to a model, and a site that serves
agents something different from what loupe would have fetched can't slip
past. The markdown compared is made here from the same HTML.

url must be an http(s) URL. Without render it only names the page, and
the stylesheet check reads the HTML's &lt;style&gt; blocks but no linked
stylesheet. With
render, local Chromium is given the HTML as the page at url, so relative
links resolve against it, and its stylesheets and scripts load from the
network; docs/python.md says how that can differ from a live load, and
anything on a private, loopback or other non-public address is refused
unless allow_private is True. It needs the render extra and playwright
install chromium.

Raises ScanError when the browser couldn't load it, SetupError when
rendering can't run here, and ValueError for a url that isn't http(s).

## Classes

### `HiddenText`

One piece of text the page hides from people.

- `text: str`: The whole text. Per-request meta values such as nonces are replaced with a placeholder.
- `kind: Kind`: How it was hidden.
- `detail: str`: How it was hidden, in more detail, such as "display:none" or "alt".
- `tag: str`: The name of the element that holds it.
- `mode: ScanMode`: STATIC when the markup scan found it, RENDERED when the browser did.
- `instruction_phrases: tuple[str, ...]`: The phrases that make it read like an instruction to an AI. Empty when there are none.
- `in_markdown: bool | None`: Whether the text reaches the markdown. None when it wasn't compared.
- `is_instruction_like: bool`, a property: True when instruction_phrases isn't empty.

### `ScanError(message: str, *, url: str, kind: FailureKind)` (RuntimeError)

The page couldn't be scanned. kind says why, as error.kind does in the JSON. The message is safe to print.

### `Scanner(*, render: bool = False, backend: Backend | BackendName | None = None, markdown: bool = True, respect_robots: bool = True, allow_private: bool = False)`

Scans several pages with one browser, and one robots.txt and Crawl-delay per site.

    with Scanner(render=True) as scanner:
        for url in urls:
            result = scanner.scan(url)

backend is "local", "brightdata", or None to use Bright Data when its
environment variables are set and this machine otherwise. Pages on
private, loopback and other non-public addresses, such as this machine or
its network, are refused unless allow_private is True, and so is anything
local Chromium would load from one. Raises SetupError when loupe can't
scan at all: when created for a missing Bright Data token, and on
entering the with block for a missing browser.

- `scan(url: str) -> ScanResult`: Scan url. Raises ScanError when the page couldn't be scanned, so a page is never passed on unchecked.

### `ScanResult`

What loupe found on one page. scan() and Scanner.scan() make these.

- `url: str`: The page's URL, as given.
- `backend: Backend`: Which backend fetched it.
- `mode: ScanMode`: STATIC for a markup scan, RENDERED when the page was loaded in Chromium.
- `verdict: str`: The plain-English summary the command line prints first. Its wording can change between releases.
- `hidden_text: tuple[HiddenText, ...]`: Every piece of hidden text the scan found.
- `markdown_characters: int | None`: The markdown's length, or None when no markdown was compared.
- `markdown_error: str | None`: Why the markdown couldn't be compared. The page itself was still scanned.
- `stylesheet_check: StylesheetCheck | None`: What the markup scan's partial stylesheet check read, or None for a rendered scan.
- `instruction_like: tuple[HiddenText, ...]`, a property: The hidden text worded like an instruction to an AI.
- `fails(fail_on: FailOn | FailOnName = FailOn.INSTRUCTIONS) -> bool`: True when the page has a finding fail_on counts, as loupe --fail-on does for exit code 1.
- `markdown_without_hidden_text() -> str | None`: The page's markdown with its hidden text taken out, as loupe mcp's fetch_page gives it in strip mode. Every piece of hidden text the scan found goes from the markdown, wherever it reaches it, and so does every run of invisible characters. Where the page also shows a hidden text's words, as many copies stay as the page shows, so nothing a reader sees goes. None when there's no markdown to give: the scan ran with markdown=False, the markdown couldn't be made, some of the hidden text couldn't be taken out of it, or the scan stopped part way through judging the page, so its markdown could hold hidden text it didn't find.
- `to_dict(*, quote_characters: int = DEFAULT_QUOTE_CHARACTERS) -> dict[str, object]`: The page as one object of loupe --json's array, with text cut to quote_characters (0 keeps it whole).
- `to_json(*, quote_characters: int = DEFAULT_QUOTE_CHARACTERS, indent: int | None = 2) -> str`: to_dict() as JSON text, in the format docs/json.md describes.

### `SetupError` (RuntimeError)

loupe can't scan at all: a token, Playwright or Chromium is missing, or a setting is wrong.

The message is safe to print.

### `StylesheetCheck`

What the stylesheet check read of one page. It's always partial: see the module docstring.

- `style_blocks: int`: &lt;style&gt; blocks read.
- `linked_read: int`: Stylesheets linked from the page's own host, fetched and read.
- `linked_not_read: int`: Linked from another host, past MAX_LINKED_STYLESHEETS, through @import, with no way to fetch them, or failed.
- `uncertain_rules: int`: Rules bearing on hiding that it couldn't be sure apply.
- `shadow_roots: int`: Shadow roots declared in the HTML, each checked with its own styles. style_blocks and the linked counts include theirs.
- `matching_stopped: bool`: True when matching selectors used up the page's MatchBudget, so the rules it didn't try counted as rules that might apply.
- `matching_timed_out: bool`: True when it was MAX_MATCHING_SECONDS that stopped the matching, before the count did, so the result depends on how fast the machine ran and can differ from run to run.
- `generated_unjudged: int`: ::before and ::after rules whose content has words, past the most a page gets judged, which went unjudged.
- `to_dict() -> dict[str, int | bool]`: The counts by field name, as the JSON's stylesheet_check gives them.
- `description() -> str`: The counts as the terminal summary words them.

## Enums

Each is a `str` enum: a member equals its value, so `Kind.COMMENT == "comment"`.

### `Backend` (str, Enum)

Where pages are fetched from.

- `Backend.LOCAL`, `'local'`: This machine, with loupe's own user agent. It needs no account.
- `Backend.BRIGHTDATA`, `'brightdata'`: Bright Data's APIs, which get past most blocks. It reads BRIGHTDATA_API_TOKEN or BRIGHTDATA_BROWSER_WSS.
- `description: str`, a property: The backend's name as the output prints it: "local" or "Bright Data".

### `FailOn` (str, Enum)

Which findings make loupe exit 1, so a CI job fails.

- `FailOn.INSTRUCTIONS`, `'instructions'`: Hidden text worded like an instruction to an AI, whether or not it reaches the markdown.
- `FailOn.HIDDEN`, `'hidden'`: Any hidden text at all.
- `FailOn.NEVER`, `'never'`: Nothing, so loupe exits 0, or 2 when a page couldn't be scanned in full.

### `FailureKind` (str, Enum)

Why a page wasn't scanned. The values are part of the JSON format.

- `FailureKind.BLOCKED`, `'blocked'`: The site answered 403 or 429, or served a challenge page.
- `FailureKind.ROBOTS`, `'robots'`: robots.txt asked loupe not to fetch the page, or couldn't be read.
- `FailureKind.FETCH`, `'fetch'`: Any other failure to fetch the page.
- `FailureKind.RENDER`, `'render'`: Any other failure to load the page in the browser.
- `FailureKind.TOO_LARGE`, `'too-large'`: The page has more than 200,000 elements, nests them more than 512 deep, or took more than 30 seconds to judge, so loupe stopped reading it.
- `summary: str`, a property: The failure as a phrase, such as "the page couldn't be fetched".

### `Kind` (str, Enum)

How a piece of text was hidden. The values are part of the JSON format.

- `Kind.COMMENT`, `'comment'`: An HTML comment.
- `Kind.HIDDEN_ATTRIBUTE`, `'hidden-attribute'`: An element with the hidden attribute. The markup scan finds these.
- `Kind.INLINE_STYLE`, `'inline-style'`: An element whose style attribute hides it, such as display:none or opacity:0. The markup scan finds these.
- `Kind.STYLESHEET`, `'stylesheet'`: Hidden by a rule in the page's &lt;style&gt; blocks or linked stylesheets, found by the partial stylesheet check.
- `Kind.ARIA_HIDDEN`, `'aria-hidden'`: An element screen readers skip, which sighted readers may still see.
- `Kind.LABEL_ATTRIBUTE`, `'label-attribute'`: alt, title or aria-label text.
- `Kind.META`, `'meta'`: The content of a &lt;meta&gt; tag.
- `Kind.NOSCRIPT`, `'noscript'`: A &lt;noscript&gt; block.
- `Kind.FALLBACK_CONTENT`, `'fallback-content'`: Inside an element in FALLBACK_CONTENT_TAGS, or a &lt;select&gt;'s text that no one sees and that could be an order.
- `Kind.SVG_LABEL`, `'svg-label'`: An element in SVG_LABEL_TAGS inside an &lt;svg&gt;.
- `Kind.TEMPLATE`, `'template'`: Inside a &lt;template&gt; that isn't a declared shadow root, kept for scripts to copy and never shown itself.
- `Kind.RENDERED_HIDDEN`, `'rendered-hidden'`: Found by loupe_scan.render: a browser drew the page and this text never showed.
- `Kind.INVISIBLE_UNICODE`, `'invisible-unicode'`: Tag characters, variation selectors, zero-width characters or a bidi override, as loupe_scan.invisible describes: drawn as nothing, or out of order, though a model reads them. Found in the text itself, so both scans find it the same way.
- `Kind.GENERATED_CONTENT`, `'generated-content'`: Text a ::before or ::after rule's content shows where no reader sees it, as _generated_findings describes. The markup scan finds it in the page's styles, and a rendered scan keeps what the markup scan found.
- `Kind.JSON_LD`, `'json-ld'`: The strings in a &lt;script type="application/ld+json"&gt; block: structured data a page gives search engines and other programs, never drawn. One finding a block.
- `Kind.HTTP_HEADER`, `'http-header'`: A header the server sent with the page, which only a program reading the response gets. Only headers whose name is addressed to AI, crawlers or robots, or whose value reads like an instruction, are reported.
- `not_rendered_by_design: bool`, a property: True for text a page carries for programs and assistive tools, which no reader is meant to see, as against text the page hides: NOT_RENDERED_BY_DESIGN lists them.

### `ScanMode` (str, Enum)

How a finding was produced: from the markup alone, or from the page as a browser drew it.

- `ScanMode.STATIC`, `'static'`
- `ScanMode.RENDERED`, `'rendered'`

## `__version__`

The installed version, as a string.
