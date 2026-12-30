# Use loupe with an agent

`loupe mcp` runs loupe as an MCP server, so an agent can read web pages through it. Its `fetch_page` tool fetches a page, checks it for text hidden from people, and returns the page as markdown with that text dealt with first. It runs on your machine over stdio and needs no account.

It needs the `mcp` extra, which installs the official MCP Python SDK. In the virtual environment the README's quickstart makes:

```
pip install "loupe-scan[mcp]"
```

Add the `render` extra and `playwright install chromium` too, so the server can load pages in Chromium when it needs to: `pip install "loupe-scan[mcp,render]"`, then `playwright install chromium`. Without them, the server reads pages from their markup alone and says in each header what that left unchecked.

## The tools

`fetch_page(url, render=false)` fetches the page once, scans exactly the HTML it got, and returns markdown made from that same HTML after a short header. The header is marked as loupe's note, with a line before it saying it isn't part of the page and one after it saying the page follows, since a small model in the harness read an unmarked header as the page and summarised loupe instead. For the [test page](https://devfrankduah.github.io/loupe/test-page/) it starts:

```
[fetch_page note from loupe, not part of the page]
loupe: this page hides text worded like instructions to an AI
page: https://devfrankduah.github.io/loupe/test-page/
scan: rendered in Chromium, fetched from this machine
mode: auto, rendered, as the page has scripts, elements placed where they could cover text and styles loupe can't judge without a browser
found: 11 pieces of hidden text, 6 worded like instructions to an AI, 6 reaching the markdown
markdown: 6 pieces of hidden text taken out
[end of loupe's note; the page follows]

Quillmore Q6 blender (loupe test page)
```

When the mode withholds the markdown, the note ends `[end of loupe's note]` and nothing follows it.

When a rendered scan finds text an overlay always covers, such as a cookie wall, and some of it is worded like an instruction, the note adds a line before `markdown:`: `overlay: 1 piece of text that an overlay always covers, worded like instructions to an AI, left in the markdown, as a reader may close the overlay`. By default no mode takes such text out or withholds the page for it, and `--overlay-action` changes that, as [Text under an overlay](#text-under-an-overlay) says.

When loupe leaves some of a page's `::before` and `::after` rules unjudged, past the 500 with words it judges on a page, the note adds a line before `markdown:`, such as `unjudged: 1 more ::before or ::after rule with words went unjudged, past the most loupe judges on a page`. Block mode withholds the page then, as any of those rules could hide an instruction, and says so in its `markdown:` line. Strip and flag modes return the markdown, which the text such a rule adds never reaches. When a rendered scan runs out of time for judging text that comes and goes, a line such as `unjudged: 2 text elements that come and go went unjudged, past the most time loupe takes to judge how long text shows` says so, and strip and block modes withhold the page, since any of that text could be an instruction no one has time to read. They withhold a page that tried to load another document too, which is what a person would see, and one with more than 5 million characters of text, which loupe doesn't check for text its scripts removed. So do pages with text worded like instructions to an AI that loupe didn't find out is in sight, because its time ran out or the page took the text away. Each has an `unjudged:` line of its own. Flag mode returns the markdown with that text in it. When the stylesheet check ran out of time matching the page's selectors, so another run could judge the page differently, a line says so there too: `styles: the stylesheet check ran out of time matching selectors, so the rules left counted as rules that might apply, and this result can differ from run to run`. When it was the count of matches that ran out, the line reads `styles: the stylesheet check stopped matching selectors at its limit for a page, and took the rest as rules that might apply`. Either way, on a page no browser rendered, strip and block modes withhold the markdown, since a page can use the limit up on rules that match nothing, ahead of the one that hides its instruction. None of 92 public pages saved in December reaches the limit.

`scan_page(url, render=false)` returns loupe's report on the page as structured data: the verdict, the counts, which scan ran and why (`scan_decision`, the header's `mode:` line), and each piece of hidden text's kind, how it was hidden, its element, the line its element starts on, its size, whether it's worded like an instruction and whether it reaches the markdown.

`scan_html(html, url=null)` returns the same report on HTML the agent already has, such as a page another tool fetched. loupe reads the markup alone and fetches nothing, not the page itself and not its stylesheets or scripts, so `scan_page` finds more on a page it can reach. `url` is where the HTML came from, if the agent knows: its links resolve against it and the report and the audit log name it, and without one they say `HTML given to scan_html, with no URL`. HTML over the server's 10 MB page limit is refused, and its `scan_decision` says the scan was markup only and why.

## How the tools pick a scan

A markup scan reads the HTML and applies the page's `<style>` blocks and up to five stylesheets linked from its own host for the simple ways CSS hides text, fetching those stylesheets under the same robots.txt, address and size rules as the page. It takes well under a second. A rendered scan runs the markup checks on the served HTML, including the same linked stylesheets for local fetches. It loads the page's HTML in local Chromium, which applies every stylesheet and runs the page's scripts, and takes seconds to minutes. `--scan` picks between them for every call:

- `--scan auto`, the default, runs the markup scan, and then the rendered one as well when the page holds anything below that only a browser can judge. The rendered result is the one returned. A page with none of them, a static page whose styles the markup scan reads in full and knows to be harmless, stays on the markup scan alone.
- `--scan markup` never opens a browser, whatever a call asks.
- `--scan render` always does.

A call's `render=true` asks for a rendered scan in auto mode whatever the page holds, and changes nothing under `--scan markup` or `--scan render`. The header's `mode:` line says which scan ran and why, such as `mode: auto, rendered, as the page has scripts`. If auto wants a browser and Chromium isn't installed, the header says so, names what it found, says that covered text, shadow DOM, frames and what scripts do weren't checked, and gives the install command, and the markup scan's result is returned. If Chromium is installed and doesn't start, or the page won't load in it, crashes it or outruns its limits, the header says that instead, and strip and block modes withhold the page: a page can hang or crash the browser on purpose, to be read by the scan that sees less. Flag mode still returns the markdown, and `scan_page` the markup scan's findings. A server started with `--scan markup` names what it found that it didn't check in a browser.

As it starts, the server looks for a Chromium that works, and if there's none it says on standard error what that means and what to install. A server started with `--scan markup`, or with `--upstream`, never needs one and doesn't look.

`--require-browser` closes the gap a missing browser leaves. Strip and block modes then withhold any page holding something only a browser can judge that no browser read, and the `markdown:` line says what it holds. That covers a machine without Chromium, `--scan markup` and `--upstream`, whose pages loupe never renders. Most pages run scripts, so most HTML pages are withheld there, while markdown from an upstream seldom holds anything of the kind. It can't go with `--mode flag`, which withholds nothing.

A page that runs scripts can show text its markup hides, as many pages do with a menu or an article a stylesheet keeps hidden until a script reveals it, so a markup scan can't be sure that text stays hidden. When a markup scan finds hidden text on such a page, the verdict says so, and the findings stay as they are. Under `--scan markup` the header's first line reads `loupe: this page hides text worded like instructions to an AI, though the page runs scripts, which may show some of the hidden text, and a markup scan doesn't run them (--scan render, or the default --scan auto, does)`; when auto couldn't use a browser, it ends `and without a browser loupe couldn't run them` instead. `scan_page`'s `verdict` adds the same as a sentence of its own.

What makes auto render a page, found from the HTML and the styles the markup scan read, rules that might apply included:

- Frames: an `<iframe>`, `<frame>`, `<object>` or `<embed>` that isn't hidden. Its document isn't in the page's HTML.
- Shadow roots: a shadow root declared in the HTML with `<template shadowrootmode>`. The markup scan applies its own styles but not `:host`, `::slotted` or slots.
- Markup browsers read differently from loupe's parser, which nests elements the way their tags are written: an unclosed `<b>` or `<a>`, which a browser carries on into what comes next, a `<p>` inside a `<p>`, `<div/>`, or text loose in a table, which a browser moves out of it. Any of these can put text under a style that the markup doesn't show it under. So can a rule that needs a `<body>` or `<tbody>` the page leaves out, and, on a page without a modern doctype, a class or an id written in another case.
- Scripts: a `<script>` that runs, one with no `type`, a JavaScript type or `module` and a source or code, or an event handler attribute such as `onload`. A script can hide, add, move or cover anything, and a shadow root it attaches is in no HTML. JSON-LD and other data blocks don't count, and neither do scripts inside `<noscript>` or an ordinary `<template>`.
- Stylesheets the markup scan couldn't read: one on another host, past the first five, behind `@import`, or that failed.
- Style rules it couldn't settle: a rule bearing on hiding inside `@supports`, `@layer`, `@container`, `@scope`, `@starting-style` or any at-rule it doesn't know, a media query about anything but the viewport's width, height or orientation, or a selector it can't match or that a browser could read otherwise. loupe's selector library knows some pseudo-classes no browser has, such as `:-soup-contains()`, and matches some others differently, such as `:empty`, so loupe settles only the selectors both read alike.
- A rule for what has the focus, on a page that gives something the focus as it opens, one for `:target` or the focus on a page whose address has a `#` part, and one for `:visited` or `:link` on a page with a link whose address is empty, which a browser takes for one that's been followed.
- Elements placed where they could cover text: `position` `absolute`, `fixed` or `sticky`, `relative` with an offset or a `z-index`, a negative `z-index`, any `transform`, `translate`, `rotate`, `scale` or `offset-path`, a negative margin or `text-indent`, one that could be, such as `calc(1em - 9rem)`, grid placement (`grid-area`, `grid-row`, `grid-column`), or an open `<dialog>`. A box with no text of its own counts too, such as a `<video>` with a poster or a `<canvas>`. Only a browser can tell what's painted over what.
- A property loupe doesn't know to be harmless. It holds a list of those that can't hide, move or cover text on a page with nothing else here, such as `padding`, `font-weight` and `border-radius`, and a page that sets any other, such as `float`, `column-width` or one with a `-webkit-` prefix, needs a browser. A list of what can hide text would always be missing one.
- Styles the markup scan can't judge: `overflow` set to anything but `visible`, since a size, a `line-height` or an indent can clip the box's own text away; opacity that multiplies down to under 0.25, that leaves the text's colour under 1.9:1 against what's behind it, or that's set with `var()`; a `display` that sets boxes side by side, such as `flex`, `grid` or `inline-block`; a height set on a box that text could run out of; text that comes to under 5px once the sizes and the `zoom` set around it are counted, or that's sized in a unit it can't work out, such as `vw`; `filter`, `backdrop-filter`, `mix-blend-mode`, `mask`, `content-visibility`, `-webkit-text-fill-color` or `contain` that can hide; a `clip` or `clip-path` that doesn't clip to nothing; and any hiding property set with `var()`, a math function such as `calc()` or `clamp()` that isn't a font size in px, em, rem and vw, an escape, or any other value the markup scan doesn't read. A browser drops a value it can't parse, which leaves the declaration before it in force, and keeps one it can, so only a browser can say what such a value does. So does a page whose stylesheets use up the markup scan's budget, two million selector matches, or the 20 seconds it has as a backstop, after which the rules it didn't try count as rules that might apply.
- Styles that draw text and can leave no one able to read it: a `zoom` under 0.5, letters pulled together by 0.5px or more or set over 24px apart, words pulled together by 5px or more, a `line-height` that's a length or under 0.9, `font-size-adjust`, `-webkit-text-security`, a text outline over 0.5px, a line through or under text thicker than 2px, an outline over 3px or drawn more than 3px from its box, a border over 12px, or over 5px on a box under 8px high, `border-image`, a shadow inside a box or a solid one reaching over 6px outside it, more than two shadows on text, a font that draws pictures for letters, such as Webdings, ahead of an ordinary one, and a picture given as an element's `content`. An em counts as 16px.
- An animation whose `@keyframes` change anything the scan reads, a `::first-line` or `::first-letter` rule that sets a colour or could make text unreadable, and a `::before` or `::after` box with a place, a height or a background of its own. The same goes for a part of a file button, a slider, a meter, a progress bar, or a date, time or colour field that's on the page.
- Text a browser draws by rules of its own: in an `<svg>` or a `<marquee>`, in the parts of a formula that it leaves out, moves or colours, such as `<mphantom>` or `mathcolor`, or in a formula but outside the elements that hold its letters, such as `<mtext>`. An `<option>` that's in no list, a page's second `<title>`, and text in `<fencedframe>`, `<geolocation>` and a few more elements that Chromium draws a button or nothing for count too.
- Colours it can't compare: text whose colour, or the colour behind it, is set in a notation it doesn't read, such as `hsl()`, `light-dark()` or `color-mix()`, or with a `var()` it can't resolve, and text where only one of the two colours is declared and, against a browser's default black text or white page for the other, they'd be too close to see. Text that would be too close in colour to what one of the backgrounds around it is laid on counts too, such as white text in a black box on a white page: a browser doesn't paint every background where the text is, and a table's isn't behind its caption. Text on an image or a gradient of several colours counts too, since a rendered scan judges it from its pixels. So do a table column with a background of its own, and links a `<body>`'s `link` attribute colours like the page.
- Markup that lays text out in ways the markup scan doesn't follow: a table with both `rowspan` and `colspan`, or floated with `align="right"`, a `<bdo>` or a `dir` below `<html>` that isn't `ltr`, two open `<details>` with one `name`, and a `<meta name="color-scheme">` that asks for dark alone.
- Stylesheets a browser may not read: any with a `title`, since it reads one titled set, any inside `<math>`, and any on a page with a `<meta http-equiv>` of `content-security-policy` or `default-style`. A stylesheet that uncovers hidden text for loupe and that a person's browser drops would leave the text hidden from the person alone.
- Content that opens on a click: a closed `<details>` or `<dialog>`, or an element with `popover`.
- A `<meta http-equiv="refresh">` or a `Refresh` header that sends a browser to another address within 5 seconds, since what a person reads is the other page.
- A linked stylesheet on a page that isn't in UTF-8, or linked with a `charset` of its own, since a browser reads one that doesn't name its encoding in the page's or the link's.
- A response header that changes what a browser shows: a policy that can turn a stylesheet off, such as `Content-Security-Policy`, on a page with styles, a `Content-Language` on a page with a `:lang()` rule, and the type `application/xhtml+xml`, which has the page read as XML. loupe's browser gets these headers with the page. One whose policy is a `sandbox` without `allow-scripts` can't be checked in a browser at all, since it stops loupe's own checks, so strip and block modes withhold it.
- A drop-down that shows a choice longer than 10 words or 100 characters. Its box may be too small for all of it, and only a browser can tell.
- Text worded like instructions to an AI that the markup scan takes for text people see. There are more ways to put text out of sight than a list can name, and this is the text that matters most, so a browser says whether anyone sees it. It's looked for only on a page with none of the above. Of 92 public pages saved in December, 2 had none of the above, and neither had such text.

An element whose text the markup scan already finds hidden still counts. Its box can be laid over other text, as a white box with one white letter in it can, a long line pushed off the page can reach back onto it, and something inside it can be brought back into sight, such as a paragraph with a `font-size` of its own in a box set to `font-size: 0`. What a browser draws nothing of doesn't count, and neither does what's inside it: an element with `display: none`, one with the `hidden` attribute that no style displays, a `<style>`, a `<template>` or the like, and one placed `absolute` or `fixed` and either see-through or clipped to nothing, as text for screen readers often is. Scripts count wherever they run. Most pages on the web run scripts, so in practice auto renders most pages and saves the browser on static ones.

Neither tool quotes hidden text in what loupe writes itself, because repeating a hidden instruction hands it straight to the model. That covers `fetch_page`'s header and `scan_page`'s report. It doesn't cover the page: in flag mode `fetch_page` passes the page's markdown through unchanged, hidden text and all, because that's what flag mode is for. A finding is described by its kind, location and size, and errors are given in loupe's own words, since an error from a site can carry text the site chose. `loupe mcp --quote-hidden-text` lets `scan_page` include each piece of hidden text, cut to 160 characters, for when you're the one reading the report. A lone surrogate in it, half of a character a page's script can leave in the text a browser hands back, is shown as an escape such as `\ud800`.

## The three modes

Whoever starts the server picks what `fetch_page` does with hidden text, and every call gets the same mode:

- `--mode strip`, the default, takes every piece of hidden text loupe finds out of the markdown, wherever it reaches it, and returns the rest. Markdown left empty where text went is tidied away with it: a bullet, heading or quote with nothing left, empty bold or italic markers, an emptied link title, and a link with no text left. Where the page also shows a hidden text's words, the copies a reader sees stay, as [what strip keeps](#what-strip-keeps) describes. For a text loupe couldn't count that way, every copy goes, and if taking it out leaves a new copy behind, loupe tries again; after five rounds it withholds the markdown rather than return it with hidden text still in it. It looks for each piece only where its rarest word is, so the work grows with the page, and a page built to make that search take more than 50 million word comparisons, such as one word repeated throughout, is withheld too. So is one that uses up the stylesheet check's limit where no browser renders it, as above.
- `--mode flag` returns the markdown unchanged, with the header saying how much hidden text reached it. The model reads the hidden text, so use it only when you want the page as it is.
- `--mode block` withholds the whole page when any hidden text is worded like an instruction to an AI, or when loupe left some of its `::before` and `::after` rules unjudged, and treats any other page as strip mode does.

A fourth, `--mode visible`, is experimental. It turns strip mode round: where strip takes out what loupe finds hidden, visible hands over only the words a browser's screenshots show, so a way of hiding text that loupe has never seen leaves nothing behind. loupe takes a screenshot of the page with a word's letters drawn and another without them, and counts the word as shown when at least half its letters make a difference to it that an eye could see, are 6 pixels high or more and aren't mixed up with another word's. The rest is left out, and the header's `markdown:` line says how many words that was. Every page is rendered, so it needs Chromium and takes longer, and a page with no Chromium to read it is an error. It doesn't go with `--scan markup`, `--strip instructions`, `--overlay-action` or `--upstream`. What it leaves out that a person could have read is in [LIMITATIONS.md](../LIMITATIONS.md).

loupe decides whether text is worded like an instruction from a short list of phrases, so plenty of manipulative text passes as not instruction-like. Strip mode takes out all the hidden text it finds, whatever the list says, unless the server was started with `--strip instructions`.

## Strip policies

`--strip` picks which hidden text strip and block modes take out. `--strip hidden`, the default, takes out every piece, as above. `--strip instructions` takes out only the pieces worded like an instruction to an AI, along with any run of invisible characters, which no reader sees, and leaves the rest of the hidden text in the markdown. The header then counts what it left in, in a line such as `markdown: 1 piece of hidden text taken out, and 2 pieces of hidden text not worded like instructions left in, as this server takes out only those`, and the server's instructions and `fetch_page`'s description tell the model so before it calls. Block mode under `--strip instructions` still withholds a page that hides an instruction, and leaves the hidden text in any other page. Flag mode is the same under either.

`--strip instructions` costs a reader less of the page, since alt text, labels and text a page hides for its layout stay. It also leaves in whatever manipulative text the phrase list misses, such as a hidden review or a false fact, so keep the default unless losing that text matters more to you. On the 84 ordinary pages [hijack-rates.md](hijack-rates.md#strip-policies) measured, it took out nothing, where the default took 3.5% of what a browser lays out and 26.9% of `fetch_page`'s markdown in 0.11.0, and every hidden canary stayed out under either policy, since each one's instruction is worded the way the phrase list catches.

A tool call can't pick the policy, so a page can't talk an agent into asking for less stripping. `loupe mcp --config PATH` reads `strip` from a settings file, as [config.md](config.md) describes, and `--strip` wins over it. The server reads no settings file it isn't given, since an MCP client often starts it in whatever folder the agent is working in, and a project's own file shouldn't be able to loosen what the server takes out.

## Text under an overlay

`--overlay-action` picks what `fetch_page` does with text a fixed or sticky element, a dialog or a popover covers wherever the page scrolls, when it's worded like an instruction to an AI. `flag`, the default, leaves it in and names it in the note's `overlay:` line, since a reader may close the overlay. `strip` takes it out of the markdown, and the `markdown:` line counts it, as in `markdown: 1 piece of text under an overlay taken out`. Copies the page shows where nothing covers them stay, as strip mode keeps hidden text's words a reader sees. `block` withholds the page, with `markdown: withheld, because text an overlay always covers is worded like instructions to an AI, and this server withholds such a page`. Under either, the server's instructions and `fetch_page`'s description tell the model so before it calls. The check tries at most 200 texts a document, for at most 3 seconds, and under either action a page with text it had no room or time left to try is withheld, with `markdown: withheld, because loupe didn't try whether an overlay always covers some of the page's text, which could be worded like instructions to an AI`, since a page could put 200 decoys under a cookie wall ahead of its instruction. `flag` hands such a page over, and its note says how many texts went untried.

Text under an overlay that isn't worded like an instruction is left in under every action, since a cookie wall covers the whole page and taking its text out would leave nothing. The action works with any `--mode`, so `--mode flag --overlay-action block` returns hidden text unchanged but withholds a page with an instruction under a cookie wall. Strip can't go with flag mode, which promises the markdown comes back unchanged, so the server refuses to start with both. Only a rendered scan finds text under an overlay, so a page `--scan auto` reads from its markup alone gets no action. `--config PATH` reads `overlay-action` from a settings file, and the flag wins over it.

The default stays `flag` because a page can't tell an ordinary cookie banner from one hiding an instruction until a reader closes it, and the phrase list's word for "instruction" is all the action has to go on. On the 18 December rescan of public pages, the overlay check listed 52 texts on 11 of the 75 pages scanned in full, none worded like an instruction, so `strip` and `block` would have changed none of them, while the under-overlay canary's instruction reached Qwen3 4B in 20 of 20 trials through the default. On 21 December it reached the model in none of 20 under `strip` and none under `block`, and the control's printed instruction in 20 of 20 under each. Every answer under `strip` summed up the article and none under `block` did, as [hijack-rates.md](hijack-rates.md#under-an-overlay-with-each-overlay-action) shows.

## What strip keeps

Strip never takes out text a reader can see. A hidden text's words often show elsewhere on the page: a heading repeats an image's `alt` text or a link's `aria-label`, a paragraph repeats the meta description, or a menu is laid out twice, once for phones and once for wider screens, with one copy hidden. So loupe counts how many copies of each hidden text a reader sees, and that many stay.

- A markup scan lays the page's text out in order, the way markdownify writes it: every piece of text, counted as seen unless a finding holds it, and each image's `alt` text and title and each link's title, where markdownify puts them. When the markdown has one copy of a hidden text for each place the page holds it, loupe pairs them in order and takes out the copies at hidden places only. A heading that repeats an image's alt text keeps its place, and the alt text goes.
- A rendered scan counts the copies in the text the browser drew, less those inside text the browser found hidden. That gives the number a reader sees. It can't tell the copies apart, so loupe pairs them with the markup scan's order only when that order agrees with the browser's count, and otherwise keeps the first copies, as many as a reader sees, and takes out the rest.

Once a text's hidden copies are out, words that join into a new copy are words a reader sees side by side, so they stay. Where loupe can only count, it can keep a hidden copy that comes first and take out a visible one further down. The words left are the same, but one of them sits where the page doesn't show it. Markdown from Bright Data comes from another converter, so its copies pair with loupe's order only where that converter writes the page the same way, and loupe counts otherwise. Text marked `aria-hidden` counts as hidden, though a sighted reader often sees it, because the markup alone can't tell whether something else hides it too. And when loupe can't count at all, every copy goes, as it did before 0.11.0: a rendered page whose text runs past 5 million characters, or a page that would take more than 50 million word comparisons to count.

## What strip can't promise

- The markdown is loupe's own conversion, made with markdownify, and approximates what other tools produce. Strip guarantees only that loupe's markdown no longer contains the hidden text loupe found. If the agent also fetches the page another way, that copy wasn't checked.
- Text coloured like a background loupe can't judge gets through. loupe compares text with a solid colour behind it, and a rendered scan judges text on or under an image, a picture or a gradient of several colours from screenshots of it, in the page itself and for up to 15 seconds. Past that it withholds the page, in strip and block modes, which happens to one of 92 public pages saved in December. In a frame, whose text never reaches the markdown, such text counts as visible. A markup scan checks colours only where the page's styles declare both, reading `var()` only for custom properties set once, on `:root` or `html`; auto renders a page whose colours it can't settle, text on a picture included. Row 8 of the [test page's ground truth](test-page/ground-truth.md), a line coloured like its solid background, is now found in both modes and stripped.
- A markup scan lets through text a script hides, and text hidden by a stylesheet rule the partial check doesn't apply: one on another host, behind `@import`, or inside `@supports`, `@layer` or a media query it can't settle. Auto renders any page with a script, an unread stylesheet or an unsettled rule, so this applies under `--scan markup`, or when auto couldn't start Chromium, as the header then says. On the test page the two items a stylesheet class hides are caught either way.
- A rendered scan counts text in the HTML that the page's scripts take out as hidden when it reaches the markdown, since a reader never sees it. Text a script only changes, by up to four words in a row, such as a date or a clock, doesn't count, and neither does text taken out of a page whose text runs past 5 million characters.
- Two short pieces of hidden text stay, since they mostly say what a reader sees: a picture's label under 12 characters, once punctuation is dropped, such as an icon's one word, and a piece that short marked `aria-hidden`, such as a price's currency sign. Labels with no visible text between them count together, so an order cut into one-word labels goes, and one with a visible word after each label stays.
- In the markdown loupe makes itself, strip takes hidden text out by where it is on the page. Markdown it didn't make, an upstream server's or Bright Data's Fetch API's, is searched for each hidden text's words in order. There, hidden text under 12 characters stays unless it's worded like an instruction or its pieces spell one of loupe's phrases once joined, and text whose words were changed or reordered on the way can be missed.
- On ordinary pages strip still takes out a lot, because a lot is hidden. On 84 public pages 0.18.0, measured at commit `b89b3a05`, before its last changes, took 27.9% of the words out of the markdown, 17.0% on the median page, most of it text the browser hides, such as closed menus, or `alt` text and link titles the page never shows. From the text a browser lays out it took 5.2%, 0.9% on the median page, and from the text people see 1.1%: see [hijack rates](hijack-rates.md#on-ordinary-pages).

## Limits the server sets

These hold for every call. A tool call gives only a URL and `render`, and a call that gives any other argument is refused, so nothing in a call can change them, nor the `--scan` a server was started with:

- robots.txt is obeyed, read once per site and again after a day, and any Crawl-delay is waited out between pages. A site that asks for more than 30 seconds gets its first page fetched and later ones refused.
- One page at a time. Calls that arrive together wait their turn, so no site gets two requests from the server at once.
- The last page scanned answers the same call again for 30 seconds, so an agent that reads a page with `fetch_page` and then asks `scan_page` about it waits once, and the site gets one request. A page that failed, that loupe couldn't finish judging, or that needed a browser and didn't get one is fetched afresh each time.
- At most 8 calls at once, those waiting their turn included, or as many as `--calls-at-once N` says. A call past that is refused at once, saying why, with a line in the audit log, so an agent can't pile up calls, each holding its request in memory, without end. It holds with `--upstream` too.
- `--allow-domain DOMAIN` fetches only pages whose host is DOMAIN or under it, and `--deny-domain DOMAIN` never fetches one, even under an allowed domain. Give either once for each domain, as a name alone, such as `example.com`, which covers `www.example.com` too. A call naming a page outside them is refused before any request, with a line in the audit log. The local backend checks each redirect as well and refuses to follow one that leaves them. Bright Data follows redirects itself, so there only the page a call names is checked. They govern the page, not what a rendered page loads: its stylesheets, scripts and frames come from wherever it names. With `--upstream`, a call that names an address outside them, in any argument, is refused without calling the upstream. One written without its `https://` counts in an argument named for an address, such as `url`, `link` or `host`. A call naming none goes through, since there's nothing to check, and so does one that only mentions an address in a longer text, such as a message to post. The redirects the upstream follows, and the pages it finds itself, are its own to limit.
- A page must be no larger than 10 MB, counting what a compressed page expands to, and compressed with gzip or deflate if at all. On the local backend it must arrive within about 60 seconds, its redirects included, and through Bright Data within 100 seconds. The markdown returned is cut to at most 60,000 characters, which `--max-characters N` changes.
- A page with more than 200,000 elements, or one nested inside more than 512 others, or that takes more than 30 seconds to judge, is too large to judge, and the tool refuses it and says which. Chromium's parser nests no deeper than 512, and the largest of 92 public pages saved in December had 10,690 elements.
- A rendered scan refuses a page whose browser-built document passes that element limit, gives the page's scripts 1,024 MB of heap, and stops the browser after 300 seconds, or on Linux and macOS once the render's processes hold more than 4,096 MB. [threat-model.md](threat-model.md) says what each system enforces.
- Only public addresses are fetched, redirects and stylesheets included, so a page can't send the agent to this machine or your network. `--allow-private-addresses` lifts that, for testing or a network you trust. Each request connects to an address that passed the check, and to nothing else, while the Host header and TLS's server name and certificate check stay the site's own name, so a name that resolves to a private address the second time it's looked up (DNS rebinding) can't get past it. The server connects directly for this, ignoring proxy settings in its environment, though it trusts a CA bundle that `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE` or `SSL_CERT_FILE` names. In a rendered scan, the page's HTML is fetched this way, and every request Chromium then makes for the page, its stylesheets, scripts, images, frames, redirects and WebSockets included, goes through a proxy on this machine that applies the same check and connects only to the address that passed. Requests it refuses are counted in the scan's notes. WebRTC, which sends UDP itself and so never goes through an HTTP proxy, is set to send no UDP but through one, so a page can't use it to send STUN packets to an address on your network.

The local backend fetches from your machine with loupe's own user agent. `--backend brightdata` fetches through Bright Data's Web Unlocker instead, for sites that turn loupe away, and reads the token from `BRIGHTDATA_API_TOKEN` in the server's environment, as the command line does. Without `--backend`, the server uses Bright Data when that variable is set. The markdown is made from the fetched HTML on this machine either way, so the server never fetches a page twice.

## Audit log

Start the server with `--audit-log PATH` and it adds a line to PATH for every tool call, so you can see afterwards what your agent read and what loupe did about it:

```
loupe mcp --audit-log ~/loupe-audit.jsonl
```

Each line is one JSON object. It holds the time in UTC, the tool, the URL, the backend, the mode, the strip policy, which scan ran and why, a verdict, what `fetch_page` did with the markdown, how many pieces of hidden text loupe found by technique, how many pieces of text under an overlay worded like instructions it left in markdown it handed over (`overlaid_instruction_like`, 0 when the markdown was withheld, for `scan_page` and when `--overlay-action` took them out), how many `::before` and `::after` rules it left unjudged (`generated_unjudged`), how many texts that come and go it left unjudged (`flashes_unjudged`), whether the stylesheet check ran out of time matching selectors, so the result could differ from run to run (`matching_timed_out`), why a page that needed a browser was read from its markup alone (`fell_back`: `no-browser` where Chromium isn't installed, `browser-failed` where it didn't start or the page failed in it, and null for any other page), and where each piece it took out was: its kind, element, line in the HTML, how it was hidden, which scan found it, its length, and whether it was worded like an instruction. A call that failed gets a line too, with loupe's own message, and `cached` says whether loupe answered from a page it already had: the last one it scanned, or, through `--upstream`, one in its cache. The verdict is one of `hides-instructions`, `hides-text`, `no-hidden-text`, `not-scanned` and, for a result through `--upstream` with no text in it, `no-text`, and the outcome one of `stripped`, `unchanged`, `flagged`, `withheld`, `reported` (for `scan_page`) and `failed`. Text under an overlay counts as visible, so the verdict leaves it out: a page that handed the agent an instruction under a cookie wall can read `no-hidden-text`, and `overlaid_instruction_like` is what shows it.

The log never holds hidden text, the page's markdown, or anything else the page wrote, apart from its URL, which is kept with any user name and password, and the value of any parameter named like a secret, replaced by `REDACTED` ([threat-model.md](threat-model.md#secrets-in-urls)), and is cut to 8,000 characters. Logs written before 0.13.0 have `[credentials]` there, and `loupe log` reads them back with `REDACTED`, taking out any secret parameter they kept. Its lines are ASCII, so nothing a URL holds can break one in two.

The file is opened for appending and created readable by its owner only. Two servers can share one. Every line is flushed to disk before the tool answers, and if one can't be written, the call fails with a message saying so, so the agent never gets a page the log doesn't show. A server that can't open its log doesn't start.

The server rotates the log before a line would take it past 100 MB, or the MB `--audit-log-max-mb` gives, renaming PATH to PATH.1 and each older log up one number, so PATH.1 is always the newest. It keeps 5 rotated logs, or as many as `--audit-log-keep` says, and deletes the oldest. Servers sharing a log take turns, so it's rotated once. Before each line, a server checks that the file at PATH is still the one it's writing to, and opens PATH again if another server rotated it or a tool like logrotate moved or deleted it. A log that can't be rotated fails the call, as a line that can't be written does. A single line bigger than the limit still goes into an empty log.

```
loupe mcp --audit-log ~/loupe-audit.jsonl --audit-log-max-mb 50 --audit-log-keep 10
```

Each line is chained to the one before it. `seq` numbers the records, one more than the line before, and `prev` is the SHA-256 of the line before, as written without its line break; the first line of a log has 64 zeros there. The chain runs on across rotation, so the first line of a new PATH names the last line of PATH.1, and through every server sharing the log, since each takes a lock on the file before it reads the last line and adds its own. A line cut short, say by a crash, gets a line break before the next record, so the next record starts a line of its own.

`loupe log verify LOG` walks the chain from the oldest rotated file to LOG and names each line out of place, by file and line number: one changed after loupe wrote it (the line after it holds another hash for it), records deleted (the numbers skip), lines moved or copied (a number comes again or goes back), and lines loupe didn't write. It exits 0 when the chain holds and 1 when it doesn't. Give it the path `--audit-log` was given: it reads LOG.1 and on itself, oldest first.

The chain can't show lines deleted from the end of the log, or from the start of its oldest file, which looks like rotation. `verify` prints the last line's hash: keep it where this machine can't change it, such as another machine's log, and pass it to `--head` next time, and `verify` fails if the log no longer holds that line, which also catches a log written anew from the start. Anyone who can write the log can also rewrite every line after the one they change, so the chain shows changes only up to the last hash kept elsewhere. Lines from before 0.13.0 have no chain: `verify` counts those at the start of a log and checks from the first chained line on.

```
loupe log verify ~/loupe-audit.jsonl
loupe log verify --head 3f6c...e1 ~/loupe-audit.jsonl
```

`--audit-log-heads FILE` keeps those hashes as the log goes. Each time the log rotates, and when the server exits after writing to it, loupe adds a line to FILE with the last record's `seq` and hash. It never changes a line there and adds none when it starts, so the head from before still shows records cut while no server ran. Servers sharing a log add their heads under the log's lock, in the order of its lines. A head that can't be added fails the call before the log rotates, as a line that can't be written does, and when one can't be added as the server exits, loupe says so on stderr. A server that's killed, rather than ending when its client closes its input, adds no head as it stops, so the records it wrote since its last head have none until another server adds one.

`loupe log verify --heads FILE LOG` then checks that the log holds each record a head names, as loupe wrote it, and names the head when it doesn't: the record was changed, the log ends before it, or the log holds no records. A head naming a record older than the oldest kept was rotated out and is passed over. The newest head never is, since each rotation adds a newer one, so a log replaced by one numbered past every head fails, as does a log that a server sharing it without `--audit-log-heads` rotated past the newest head. Records written after the newest head have only the chain. The server could cut FILE as easily as the log, so keep it where whatever writes the log can't change it. loupe only adds to its end, so FILE can be a file the system lets nothing but grow, as `chattr +a FILE` makes one on Linux and `chflags sappnd FILE` on macOS, both run as root. A new log needs a new heads file.

```
loupe mcp --audit-log ~/loupe-audit.jsonl --audit-log-heads ~/loupe-audit.heads
loupe log verify --heads ~/loupe-audit.heads ~/loupe-audit.jsonl
```

`loupe log summary` adds one or more logs up: the calls and when they were made, the tools and backends, how many pages hid instructions or other text, what loupe did with them, the hidden text found by technique, the pages that hid instructions, most often fetched first, the pages that handed the agent text under an overlay worded like instructions, listed the same way, how many calls went to pages with `::before` and `::after` rules loupe left unjudged, and how many to pages with text that comes and goes it left unjudged, and each host's calls by verdict, the host with most calls first. `--json` prints the same as JSON, with every page and host listed. It skips any line that isn't a record this version of loupe writes, and says how many it skipped.

`--since WHEN` keeps only the calls from WHEN on. WHEN is a span back from now, such as `30m`, `12h`, `7d` or `2w`, or a date or time in ISO 8601, such as `2026-12-01` or `2026-12-01T09:30Z`, taken as UTC when it has no offset. The summary says how many earlier calls it left out.

```
loupe log summary ~/loupe-audit.jsonl
loupe log summary --since 7d ~/loupe-audit.jsonl*
```

`loupe log export` writes each record to standard output as it reads it, one row a call, as CSV with a header row or, with `--format json`, as a JSON array. It takes `--since` too. The columns are `time`, `tool`, `url`, `host`, `backend`, `mode`, `strip`, `scan`, `verdict`, `outcome`, `hidden`, `instruction_like`, `taken_out` (how many pieces strip took out), `cached`, `error`, `overlaid_instruction_like`, `generated_unjudged`, `matching_timed_out`, `flashes_unjudged` and `fell_back`, and one a line doesn't have is empty, apart from the counts, which are 0, and `matching_timed_out`, which is false, or `null` in JSON. A URL is whatever the agent asked for, so a CSV cell starting with `=`, `+`, `-`, `@`, a tab or a carriage return gets a `'` in front, and a spreadsheet shows it as text instead of running it as a formula. Every cell of a record is quoted, so a carriage return or a line break in a value stays in its cell, and a NUL, which a spreadsheet would cut the cell at, is written as U+FFFD.

```
loupe log export ~/loupe-audit.jsonl > audit.csv
loupe log export --format json --since 2026-12-01 ~/loupe-audit.jsonl > audit.json
```

`loupe log dashboard` writes the logs as one HTML page, to the file `-o` names: how many calls, how many went to pages hiding instructions, how many pieces strip took out, how many calls handed the agent instructions under an overlay and how many left `::before` and `::after` rules or text that comes and goes unjudged, the calls each day stacked by verdict, a week to a column over a span longer than 62 days, the hidden text found by technique, each host's calls and findings, the pages strip took most out of, and the pages that handed the agent instructions under an overlay, most calls first. Each chart has a table with the same numbers, and the lists stop at 20, as the summary's do. It takes `--since` too. Every URL and name from a log is shown as text, with any character that draws nothing written as an escape, and the page runs no scripts and loads nothing: its Content-Security-Policy allows its own stylesheet, by its hash, and nothing else, as the HTML report's does.

```
loupe log dashboard -o audit.html ~/loupe-audit.jsonl*
```

None of these commands needs the `mcp` extra, so you can read a log on a machine that doesn't run the server.

### The summary as a resource

`loupe mcp --audit-log PATH --audit-resource` also offers the log's summary as an MCP resource, `loupe://audit/summary`, so whoever runs the agent can ask the server what it fetched and took out without opening the log. Reading it gives what `loupe log summary --json` gives for PATH and its rotated files, as JSON, except that the pages hiding instructions and the hosts are cut to the 50 most often fetched of each, with `more_pages_hiding_instructions` and `more_hosts` counting the rest. URLs have their secrets replaced as `loupe log` replaces them, the log's path isn't in it, and no hidden text ever is, since the log holds none. A read adds up the whole log, so it counts toward `--calls-at-once` like a tool call, and is refused at once past it. It works under `--upstream` too.

It's off unless asked for: a client may hand resources to its model, and the summary names every URL the agent asked for, which a page may have steered it to. Those URLs came from the agent's own calls, so the model has seen them before, but the summary puts them in front of it again, together.

```
loupe mcp --audit-log ~/loupe-audit.jsonl --audit-resource
```

## In front of another MCP server

`loupe mcp --upstream COMMAND` puts loupe between your agent and another MCP server, such as one that fetches pages through a service. loupe starts COMMAND as a child process, split as a shell splits it and with loupe's own environment, so the upstream gets the credentials it reads from there. The agent gets the upstream's tools in place of loupe's own, once loupe has read their listing, and loupe's instructions in place of the upstream's. Each call goes to the upstream with its arguments unchanged. Before the agent sees the result, loupe checks every text in it as `fetch_page` checks a page and deals with the hidden text in the server's `--mode`, under the same note, which never quotes hidden text. loupe fetches nothing itself.

Bright Data's [MCP server](https://github.com/brightdata/brightdata-mcp) runs locally with `npx @brightdata/mcp`, which needs Node.js, and reads your API token from `API_TOKEN`. Its README lists the other variables it reads. To put loupe in front of it, give your client loupe's command with `--upstream` and the token, as in this `mcpServers` entry:

```json
{
  "mcpServers": {
    "bright-data-through-loupe": {
      "command": "/path/to/loupe-env/bin/loupe",
      "args": ["mcp", "--upstream", "npx @brightdata/mcp", "--audit-log", "/path/to/loupe-audit.jsonl"],
      "env": {"API_TOKEN": "..."}
    }
  }
}
```

A client that adds servers from its command line takes the same arguments after `loupe mcp`, as the sections below show. Either way the token is stored in the client's configuration in plain text. If your client doesn't find `npx`, give its full path inside the quotes.

Since a page can try to change an agent's MCP settings, Bright Data's server asks the person at the client before it returns one that mentions them, `npx -y` or `mcpServers` for instance. loupe can't pass that question on, so behind loupe such a page never arrives, and the agent gets the server's refusal in its place. `"env": {"API_TOKEN": "...", "CONTENT_GATE": "off"}` turns that check off, and leaves the page to loupe's.

How loupe reads the upstream's list of tools, each time a client asks for it:

- A client hands an agent the whole of a tool's listing, and may show a person only its name. So loupe reads every string in it as it reads a page: the name, title and description, and all of the argument schema. In strip mode it takes hidden text out of the words, and leaves a tool off the list when the text is where a call depends on it, such as an argument's name or a default. Block mode leaves off any tool that hides an instruction. Flag mode lists each tool as the upstream does, with a note before the description of one that hides text.
- Whoever runs loupe is told on standard error which tool hid something, which is worded like instructions to an AI in plain sight, and which changed after loupe first listed it, as a tool can once a person has approved it. loupe doesn't hold a changed tool back.
- Icons, metadata and output schemas are left out of the list. When the upstream can't list its tools, the agent gets loupe's own message, never the upstream's.
- An upstream's instructions, prompts, resources, log messages, progress messages and notices of a changed list go nowhere, and loupe answers none of its requests to ask the person or the model something. A client that caches the tool list sees a change when it next asks.

How loupe reads a result:

- A text that starts as an HTML document does is scanned as HTML, and comes back as markdown loupe made from it, as `fetch_page`'s page does.
- A JSON object with a `content` string, the shape Bright Data documents for its `web_fetch` tool, keeps its shape. loupe reads `content`, as HTML when `format` is `html` or it starts like a document, and puts its own text in its place. The object's other fields are read as below, and when they hide something, a second note at the top of `content` says so.
- In any other JSON, loupe reads each string by itself, names included, and JSON inside a string too. Strip mode takes hidden text out of the string it's in and leaves the rest as it was, so the JSON still parses under the note. JSON holding more than 10,000 strings with markup in them is withheld.
- Any other text is read as markdown, as a CommonMark reader with tables reads it: loupe uses markdown-it-py, which the `mcp` extra installs. The HTML in it, in blocks or inline, is scanned as that reader writes it, comments and hidden elements included, and its code, in backticks or a fence, is read as the text a reader shows, so markup in code isn't markup. A line set in by four spaces is read as HTML all the same, and a text that starts and ends with a tag is read as a piece of a page too, where a fence is only text. JSON or code among other words is read with its escaped quotes undone. Text that only looks like code or a tag is read as what it is: a backtick inside an HTML block or a tag, or escaped, opens no code span, and a fence inside an HTML block is no fence. Strip mode takes the hidden text out of the markdown itself and leaves the rest as the upstream sent it. Where the markdown spells hidden text one way and the page reads it another, as an entity such as `&amp;` does, strip can't find its words, and the markdown is withheld rather than keep it. Markdown holding a stylesheet whose `::before` and `::after` rules loupe left partly unjudged is withheld in strip mode too, since those rules' words are in the markdown itself.
- The note's `page:` line gives the call's `url` argument, or else the first argument that's a web address, or else the JSON's `url`, and says `not named in the call` when there's none.
- A link's name, title, description and address are read as a page's text is, and so are an embedded resource's address and type. A resource labelled `text/html` is read as HTML however it starts.
- loupe can't read a picture, a sound or a file sent as binary, and a picture can hold words a person doesn't notice and an AI reads. Strip and block modes withhold them, with a note in their place, and flag mode passes them on under one. `--pass-unread` passes them on in every mode, for an upstream you use for its screenshots, say. One whose content isn't base64, or whose type isn't what it's sent as, is withheld even then.
- Structured content is dropped, since it would carry the page's text past loupe, so loupe lists the tools without their output schemas. When the upstream sent no text beside it, loupe sends it as JSON text, read like any other. A part's metadata, icons and date are dropped too, and who it's for and its priority are kept.
- A text longer than 10,000,000 characters is withheld unread, and markdown longer than 2,000,000. A markdown reader keeps an object for each piece of a page, and 10 MB of crafted markdown took it 4 GB.
- When the upstream reports an error, its message is read like any other text and the result stays an error. When it doesn't answer a call within five minutes, or stops, the call fails with loupe's own message.

Every scan is a markup scan, since loupe doesn't fetch the page again to render it. Text hidden by scripts, or covered by other elements, isn't found. The note says the upstream server fetched the page, and its `mode:` line names what the page has that only a browser could judge, such as `; the page has scripts, which weren't checked in a browser`. `--upstream` takes `--mode`, `--strip`, `--config`, `--max-characters`, `--require-browser`, `--audit-log` with its rotation options, and the limits below, and refuses the options that only matter when loupe fetches pages itself, `--overlay-action` among them, since a markup scan never finds text under an overlay. A settings file's `overlay-action` is left out, with a note saying so. With `--audit-log`, each call gets one line, with `upstream` as its backend and its counts added up over every text in the result, and `loupe log summary` reads it with the rest.

loupe holds the upstream to limits of its own, whatever a call asks. A call names a page when its `url` argument, or else another of its arguments, is a web address.

- A call that names a page is answered from loupe's cache for 300 seconds, so asking for the same page with the same arguments again doesn't reach the upstream, or whatever the upstream pays for. When the same call arrives twice at once, the second waits for the first and gets its answer. A call that names no page, such as a status check, is never kept, and neither is a result the upstream reported as an error. The cache holds up to 50 MB of results and drops the oldest first. `--cache-seconds N` changes how long a result is kept, and 0 keeps none.
- Calls that name one host run one at a time, with at least a second between the end of one and the start of the next. Calls to other hosts don't wait. `--host-interval SECONDS` changes the gap.
- At most 60 calls a minute go to the upstream. loupe refuses the rest, saying how many seconds until another can go, and answers from the cache don't count. `--calls-per-minute N` changes the limit.
- A result over 10 MB, its text and its images together and 500 bytes for each of its parts, is withheld, and the call fails with its size. `--max-result-mb MB` changes the limit, and the cache grows to hold five such results if 50 MB wouldn't.

A refused or withheld call gets an audit line with the outcome `failed` and loupe's message. So does one whose result loupe failed to read, such as a reply that breaks the protocol, and the agent is told the kind of error and nothing the reply said. A call answered from the cache gets a line like its first answer's, with `cached` set to `true`. Each server keeps its own limits, so two servers in front of one upstream don't share them. Without `--upstream`, these options are refused, since `fetch_page` has the limits above.

loupe's tests run all of this against a stand-in upstream on the same machine. Bright Data's own server hasn't been run through it yet.

## Claude Code

Add the server with the full path to `loupe` in loupe's virtual environment. Options for Claude Code go before `--`, and everything after it starts the server:

```
claude mcp add --transport stdio loupe -- /path/to/loupe-env/bin/loupe mcp
```

Put the server's own options at the end, such as `-- /path/to/loupe-env/bin/loupe mcp --mode block`. By default the server is added for you in the current project only. `--scope user` adds it for all your projects, and `--scope project` writes it to `.mcp.json` in the project root to share with everyone working there. In an interactive session, Claude Code asks before it starts a server from a project's `.mcp.json`, and with `claude -p` it starts one without asking.

`claude mcp list` shows whether it connected, and `/mcp` inside Claude Code shows its tools.

To use the Bright Data backend, pass the token with `--env BRIGHTDATA_API_TOKEN=...` before `--transport`, since a name straight after `--env` is read as another variable. Claude Code stores it in its own configuration file, `~/.claude.json`, in plain text. Keep the token out of `--scope project`, which would write it into `.mcp.json`, a file meant to be committed. A `.mcp.json` entry can name the variable instead, as `"env": {"BRIGHTDATA_API_TOKEN": "${BRIGHTDATA_API_TOKEN}"}`, and Claude Code fills it in from the environment of whoever starts it.

## Claude Desktop

In Claude Desktop, choose Settings from the Claude menu, not the settings inside the app's window, then the Developer tab, and Edit Config. That opens `claude_desktop_config.json`, which is at `~/Library/Application Support/Claude/claude_desktop_config.json` on macOS, `%APPDATA%\Claude\claude_desktop_config.json` on Windows and `~/.config/Claude/claude_desktop_config.json` on Linux. Add loupe under `mcpServers`:

```json
{
  "mcpServers": {
    "loupe": {
      "command": "/path/to/loupe-env/bin/loupe",
      "args": ["mcp"]
    }
  }
}
```

On Windows, use `"command": "C:\\path\\to\\loupe-env\\Scripts\\loupe.exe"`, with each backslash doubled as JSON needs. Give the full path either way, so Claude Desktop finds loupe whatever its PATH holds. Add options such as `"--mode", "block"` to `args`, and the Bright Data token as `"env": {"BRIGHTDATA_API_TOKEN": "..."}`, which is stored in that file in plain text.

Quit Claude Desktop completely and start it again. Its tools are listed under Connectors, then Manage connectors, in the menu at the bottom left of the message box. If loupe doesn't appear, its logs are in `~/Library/Logs/Claude` on macOS, `%APPDATA%\Claude\logs` on Windows and `~/.config/Claude/logs` on Linux: `mcp.log` for connecting, and `mcp-server-loupe.log` for what loupe printed. loupe prints only to stderr, since stdout carries the protocol.

## Other clients

Any MCP client that starts a local server from a command and its arguments over stdio should work, with the same command and `mcp` argument. These haven't been tried: Cursor, VS Code, Windsurf, Zed and Cline.

These instructions follow Anthropic's [Claude Code MCP documentation](https://code.claude.com/docs/en/mcp) and the MCP project's guide to [connecting local servers](https://modelcontextprotocol.io/docs/develop/connect-local-servers), as of December 2026. A test reads every configuration on this page, and in the guides, and starts loupe's server with each one's arguments, stopping before it serves.
