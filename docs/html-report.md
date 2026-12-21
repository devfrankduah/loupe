# HTML report

`--html-output PATH` writes the results of one run as a single HTML page you can open in any browser or attach to a ticket. It sits beside the usual output, so the terminal still shows the text and the exit code still says what was found:

```bash
loupe https://example.com/ --html-output loupe-report.html
```

The page has no outside files. Its styles are inline, and it follows the browser's light or dark setting.

## What it shows

Each page scanned gets a section that opens with the same verdict the text output starts with. Below it come how the page was scanned and whether the markdown was compared. A page that couldn't be scanned says why instead.

Every finding then has a box of its own, saying:

- the technique: the way the text was hidden, described as the README describes each kind
- what hid it, such as `display:none` or the attribute holding the text
- the element it was in, or that it was an HTML comment
- where it is: its line in the HTML for a markup scan, while a rendered scan has no line numbers to give
- whether it reaches the agent: yes when the text is in the markdown, and maybe when the markdown wasn't checked or the text was too short to compare
- whether it's worded like an instruction to an AI, and which of loupe's phrases it matched

After the findings, text that a fixed or sticky element, a dialog or a popover covers wherever the page scrolls, which a rendered scan lists, has a part of its own headed "Text under an overlay". Pieces worded like an instruction to an AI come first, laid out in full. The rest wait behind one closed line, such as "28 pieces of text under an overlay, none worded like an instruction", since a cookie wall or a sticky header covers ordinary text on many pages and a list of it would bury the findings. Each piece has its element, whether it was in a shadow root or a frame, the phrases it matched and its text, in the same dashed box as hidden text. A reader may close an overlay, so that text isn't a finding and is left in the markdown, but an agent reading the page gets it.

When the run covers more than one page, a list at the top links to each page's section. Findings a baseline already holds or the settings file's ignore rules leave out aren't listed, and the verdict counts them, as it does in the text.

## Text from the page

Hidden text may be written to steer an AI, and the report may be read by one, or by a person who pastes it into one. So the page treats what came from the scanned site as data:

- Every string from the page, the URL and the hidden text included, is escaped and shown as plain text. Markup in hidden text appears as the characters it was written in and never becomes an element.
- The hidden text sits in a dashed box headed "Untrusted text from the page".
- Control characters, bidi overrides, zero-width characters and Unicode tag characters are written as escapes such as `\u200b`, so a quote can't hide part of itself from the person reading it.
- The page's Content-Security-Policy allows its own inline styles and nothing else. It runs no scripts and loads nothing from the web.

Quotes are cut to `--quote-chars` characters, 160 unless set, as in the text output, and each box says when its quote was cut. `--quote-chars 0` keeps the whole text.

## How it's tested

The tests parse the page to check that hidden text written as markup adds no element or attribute to it, and that each finding's fields come out right. They also load it in Chromium and run [axe-core](https://github.com/dequelabs/axe-core) 4.14.1 in light and dark colours at desktop and phone widths, and expect no violations.

`loupe report`, which turns several JSON results files into one summary page, is a different page: it compares runs, while this one lists every finding from a single run.
