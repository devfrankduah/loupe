# Browser extension

loupe's Chrome extension checks the page in front of you for text people can't see but an AI agent reading the page would. Click its button on a page and the popup lists what it found, while the page gets a numbered outline around each piece that has a box on screen.

## What it checks

It runs the same visibility checks as `loupe URL --render`, from the same file: the build copies `src/loupe_scan/visibility.js` into the extension unchanged. It also takes the same steps. It waits for the page to settle and records what shows, then scrolls through the page one screen at a time and centres anything still hidden that a scroll animation might show. It scrolls to the text in boxes that scroll by themselves too, and puts those boxes back when it's done. Text it saw only under a fixed or sticky element, a dialog or a popover it tries at other scroll positions, up to 200 texts within 3 seconds, to find any that an overlay covers wherever the page scrolls. After a last wait it checks text on or under pictures. When styles alone can't tell it what shows, it takes two screenshots of the visible tab, one with the letters and one with their ink briefly turned off. It compares the pixels around the letters, then discards the pictures.

It also checks instructions a word at a time. A paragraph's first line may show while the box cuts off an order on the next line. loupe checks where the words fall and compares screenshots when it needs to. It finds more than four other words cut off together the same way, whatever they say, and a first line that a stylesheet hides. It scrolls back to where you were before it draws any outlines.

To that it adds the markup checks a rendered scan keeps: HTML comments, alt, title and aria-label text, meta tags, JSON-LD blocks, aria-hidden elements, noscript, fallback content, SVG labels, templates, characters that draw nothing, such as tag characters and runs of zero-width characters, and the text a `::before` or `::after` rule adds where no one sees it, in one of the page's `<style>` blocks or in one of the first five stylesheets it links from its own host, as both scans read them, apart from one on another port, whose rules the browser keeps from the extension. That's text in a box the rule's own declarations hide for certain, as long as no other rule that could apply would win on that property, on no element at all, or only on elements that are hidden themselves, as the markup scan judges it. These run on the page as it stands. The browser reads the stylesheets and matches their selectors, and the rest follows the Python package: the instruction phrases, the invisible characters, the name of each kind and what counts as hiding a box come from it when the extension is built, and the tests check the extension's findings against the package's on the same page.

To find those rules the extension reads through the stylesheets' rules, judging at most 500 with words in their content, all within 2 seconds, and the reading takes memory in step with how many rules it gets through. When it leaves rules unjudged, past the first 500 or at the time limit, the popup and the saved report say so. On a page that links no stylesheets, the scan's JavaScript heap in the page used 2 MB when it ended; with five stylesheets of 10,000 rules each, 12 MB in all, it used 28 MB, and with five of 40,000 rules each, 48 MB in all, about 100 MB used and 159 MB held. Each time it fell back under 3 MB once the scan was done.

On loupe's two test pages it finds what a rendered scan finds. That's 11 pieces on the [blender page](https://devfrankduah.github.io/loupe/test-page/), 6 of them worded like instructions, and the 6 the [animated page's ground truth](animated-page/ground-truth.md) lists, with every fade-in cleared.

## Install it

The extension isn't in the Chrome Web Store yet, though [what a listing needs](chrome-web-store.md) is ready. Build it from a clone of the repository and load it unpacked:

```bash
python3 scripts/build_extension.py
```

Then open `chrome://extensions`, turn on Developer mode, choose Load unpacked and pick the `build/extension` folder. It needs Chrome 120 or later, or another browser built on Chromium. `--zip` also writes `dist/loupe-extension-VERSION.zip`, the file a store listing takes.

## Reading the popup

The popup opens with the counts: how many pieces of hidden text it found and how many are worded like instructions to an AI, then a table by technique, and a line saying so if the check of `::before` and `::after` rules left any unjudged, or if text that comes and goes was left when the 10 seconds for judging it ran out. Below them each piece has a numbered entry with the technique and what hid it, the element, its length and any phrases it matched. The text itself comes last. It comes from the page, so it's shown as plain text in a box marked untrusted, and nothing in it is run.

The numbers match the outlines on the page. Text with no box on the page, such as a comment, a meta tag or an element with `display:none`, gets an entry and no outline. Remove the outlines takes them off the page, and Scan again checks it again.

Text an overlay covers wherever the page scrolls, such as text under a cookie wall, has a list of its own after the pieces. A reader may close the overlay, so that text isn't counted as hidden and gets no outline, but an agent reading the page gets it. Text worded like an instruction to an AI is listed open, and the rest waits behind one closed line that counts it, as in the saved report. Each entry has the element, its length, any phrases it matched and the text, in a box marked untrusted. A line under the counts says how many of those texts are worded like instructions, and another says so when the check ran out of texts or time before it tried them all.

Everything in the popup works from the keyboard. Tab moves through its buttons from the top down, and Enter or Space presses the one in focus. While a scan runs, Scan again keeps the focus and says it's busy, so pressing it again doesn't start a second scan over the first, and the focus is still there when the results come in.

## Saving the report

Save the report puts the scan in your browser's downloads as one HTML file, named for the page's host and the time, such as `loupe-report-example.com-2026-12-07T09-05.html`. It's laid out the way [`loupe --html-output`](html-report.md) lays out a page, with that report's styles and its Content-Security-Policy, which the build takes from the Python package. The file runs no scripts and loads nothing. Text from the page is written as plain text in boxes marked untrusted, with zero-width characters, bidi controls and Unicode tag characters shown as escapes such as `\u200b`, so a quote can't hide part of itself. Each piece's text is cut to the first 2,000 characters, as in the popup, and the box says so when it was. Text under an overlay comes after the findings, laid out as loupe's report lays it out.

The report has the same verdict sentence loupe gives a rendered scan whose markdown wasn't checked, which names any text under an overlay worded like an instruction, and says the extension didn't make the markdown, so it can't tell whether a piece reaches an agent. The tests save it from the popup, parse it to check that markup in hidden text adds no element, and compare its escapes and its verdict with the Python package's. They also run [axe-core](https://github.com/dequelabs/axe-core) on the saved report in light and dark colours, and on the popup with and without the list of pieces and with the list of text under an overlay, closed and open, and expect no violations.

## Firefox

`python3 scripts/build_extension.py --browser firefox` builds a copy for Firefox in `build/extension-firefox`, and with `--zip`, `dist/loupe-extension-firefox-VERSION.zip`. It's the same extension with Firefox's own keys added. They give it an id and make Firefox 140 the oldest it installs in, the first to read `data_collection_permissions`, which says it collects nothing. Where Chrome gives the extension closed shadow roots through `chrome.dom`, it reads Firefox's `openOrClosedShadowRoot` instead.

The tests check what the build writes for Firefox but run only the Chrome build, in Chromium. The Firefox build was run by hand in Firefox 155 on 27 December 2026, on 20 of the tests' pages, with the Chrome build scanning the same pages beside it. On 17 they found the same text. On two they differed by six texts: five the extension ran out of time to judge in Chromium, which allows two screenshots a second, and one that a fixed header covers only in a window as tall as Chromium's was. The last page moves to another address while it's being scanned. That ends the scan with an error in Chromium, and in Firefox the scan never ends, so close the popup and open it again.

## How it differs from a rendered scan

- It reads the page in your browser, at your window's size and signed in as you are, so it sees what you see. A rendered scan loads the page fresh at 1280 by 800.
- Chrome allows two screenshots a second. loupe gives text on pictures 15 seconds and instructions another 8 seconds, so it may check fewer texts than a rendered scan. If you scroll or switch tabs during a pair, loupe discards it. The popup and saved report count the texts and instruction phrases it couldn't judge. The instruction check skips pages over the scanner's limit of 5 million UTF-16 units of drawn text.
- It checks the page's own document. Frames aren't checked.
- A rendered scan compares the page with the HTML the server sent, to catch text a script took out before anyone could see it. The extension never fetches anything, so it can't.
- It doesn't make the markdown an agent would read, so it can't say whether a piece reaches one.
- It never sees the HTTP headers the page came with, so it reports none of them.
- Where a rendered scan reaches the bottom of a page, it waits for the network to go quiet in case more loads. The extension can't see the network and waits a moment instead.
- Its markup checks read the live page, after the page's scripts ran, where loupe's markup scan reads the HTML as sent. Whether an aria-hidden element sits inside a hidden one is decided from the browser's computed style.

## Permissions and privacy

It asks Chrome for `activeTab` and `scripting` and nothing else: no host permissions, no background script, no storage and no downloads permission, since the saved report is a file the popup makes and hands to the browser. It reads only the tab you clicked its button on, sends nothing anywhere and keeps nothing. [Extension privacy](extension-privacy.md) has the details.

The popup runs under a Content-Security-Policy of its own, stricter than Chrome's default for an extension's pages, which limits only scripts: it loads its own scripts, stylesheet and icons, and nothing else, and can't connect anywhere, so even a bug in it couldn't send what it found. Every script is a file in the extension. None runs code it makes from text, none writes HTML from text, and a test holds them to that.

The script that checks the page runs in the extension's own world, as Chrome runs every extension's scripts: it shares the page's elements but not its scripts' globals or the prototypes they change, so a page that redefines what the check calls changes nothing it sees. The extension listens for no message and lets no page connect to it, so a page has nothing to talk to. Its outlines sit in a closed shadow root, and Remove the outlines takes away only the ones it drew, never an element of the page's that has their name. A page can still remove or hide the outlines, which changes nothing the popup lists. A test runs a page that tries all of this.

What the page script finds crosses from the tab to the popup, and the popup checks it before showing or saving any of it: every piece of a kind loupe has, numbered in order, whole numbers that add up, and no more pieces or text than the script ever returns. A result that doesn't hold together is refused whole, and the popup says so.
