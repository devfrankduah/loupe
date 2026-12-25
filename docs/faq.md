# Questions people ask about loupe

### Does loupe stop instructions people can see?

No. loupe takes out text a page hides from people, and an instruction printed on the page is the same for the reader and the agent. On the control page in [hijack-rates.md](hijack-rates.md), whose instruction is printed for anyone to read, models followed it about as often through loupe as without it.

### Does loupe send pages anywhere?

Not unless you ask it to. The local backend fetches each page from your machine with loupe's own user agent, and loupe sends nothing about what it scanned anywhere. With `BRIGHTDATA_API_TOKEN` set, or `--backend brightdata`, pages are fetched through Bright Data instead, as [how-it-works.md](how-it-works.md#the-bright-data-backend) describes.

### Do I need Chromium?

For the best coverage, yes. A markup scan reads the HTML and the page's simple style rules in about 5 ms, but text that a script hides, or that's covered by another element, needs a browser to find. `loupe mcp`'s default scan renders a page in Chromium only when its markup holds something only a browser can judge, and without Chromium it says in each note what that left unchecked. [benchmarks.md](benchmarks.md) has the times: a rendered scan takes 1.5 to 2.5 s on the test pages.

### Why did loupe take out text I can see?

It shouldn't: strip keeps as many copies of a hidden text's words as a reader sees, as [mcp.md](mcp.md#what-strip-keeps) describes. Where it can only count copies, it can keep a hidden one and take out a visible one further down, which leaves the same words in a different place. Text that opens on a click, such as a closed menu or `<details>`, counts as hidden until then, since a reader doesn't see it either. If loupe took out words you can see on the page as it loads, it judged visible text hidden, and that's worth an issue, with the page's address if you can share it.

### Why was a page withheld?

Either the server runs `--mode block` and the page hides text worded like an instruction to an AI, or loupe couldn't take all of the hidden text out of the markdown, and won't hand over a page that still holds some. It also withholds a page it couldn't finish judging, such as one that crashed the browser or used up the stylesheet check's limit. The note's `markdown:` line says which.

### Does it catch instructions in other languages, or disguised ones?

The phrase list that decides what reads like an instruction has the commonest ones in French, Spanish, German, Portuguese and Chinese as well as English, and matches them through invisible characters, up to two layers of encoding, and letters that only look like the Latin ones. [how-it-works.md](how-it-works.md#what-the-markup-scan-checks) has the details. Strip mode's default takes out all hidden text whatever it says, so the list matters only for `--mode block`, `--strip instructions` and the verdict.

### Something doesn't work. Where do I start?

Run `loupe doctor`. It checks your Python, whether Chromium is installed and starts with its sandbox, how much memory a rendered page may use, whether the `mcp` extra is installed, and which Bright Data credentials are set, then says what to do about anything that isn't right. It shows no credential's value and makes no network request.

### How do I know it helps my agent?

Run `loupe bench` on it. It runs your agent on loupe's canary pages, reading each one as plain markdown and through loupe, and reports how often the agent followed the instruction each page hides, with an interval on each rate. It needs the `mcp` and `render` extras and Chromium, since it renders the pages that need a browser as `loupe mcp` does. [bench.md](bench.md) says how to plug your agent in, and the [integration guides](integrations/) show it for LangChain, LlamaIndex and MCP clients.

### What does the audit log keep?

Each call's page address, with any secret in it replaced by `REDACTED`, the verdict, and what loupe took out, described but never quoted. It holds none of the page's text, and stays on your disk, readable by you alone. [mcp.md](mcp.md#audit-log) has every field.

### What doesn't loupe catch?

Text on an image or a gradient that's coloured to vanish into it, or hidden by a stylesheet rule a markup scan can't apply, when no browser is available, hidden text under 12 characters that isn't worded like an instruction, and anything an agent reads some other way than through loupe. [mcp.md](mcp.md#what-strip-cant-promise) has the whole list, and [threat-model.md](threat-model.md) says what loupe defends against and what it doesn't.
