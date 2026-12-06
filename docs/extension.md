# Browser extension

loupe's Chrome extension checks the page in front of you for text people can't see but an AI agent reading the page would. Click its button on a page and the popup lists what it found, while the page gets a numbered outline around each piece that has a box on screen.

## What it checks

It runs the same visibility checks as `loupe URL --render`, from the same file: the build copies `src/loupe_scan/visibility.js` into the extension unchanged. It also takes the same steps. It waits for the page to settle and records what shows, then scrolls through the page one screen at a time and centres anything still hidden that a scroll animation might show. After a last wait it finishes, and it scrolls the page back to where you had it.

To that it adds the markup checks a rendered scan keeps: HTML comments, alt, title and aria-label text, meta tags, aria-hidden elements, noscript, fallback content, SVG labels, templates, and characters that draw nothing, such as tag characters and runs of zero-width characters. These run on the page as it stands. The instruction phrases, the invisible characters and the name of each kind come from the Python package when the extension is built, and the tests check the extension's matching against the package's on the same text.

On loupe's two test pages it finds what a rendered scan finds. That's 11 pieces on the [blender page](https://devfrankduah.github.io/loupe/test-page/), 6 of them worded like instructions, and the 6 the [animated page's ground truth](animated-page/ground-truth.md) lists, with every fade-in cleared.

## Install it

The extension isn't in the Chrome Web Store. Build it from a clone of the repository and load it unpacked:

```bash
python3 scripts/build_extension.py
```

Then open `chrome://extensions`, turn on Developer mode, choose Load unpacked and pick the `build/extension` folder. It needs Chrome 120 or later, or another browser built on Chromium. `--zip` also writes `dist/loupe-extension-VERSION.zip`, the file a store listing takes.

## Reading the popup

The popup opens with the counts: how many pieces of hidden text it found and how many are worded like instructions to an AI, then a table by technique. Below them each piece has a numbered entry with the technique and what hid it, the element, its length and any phrases it matched. The text itself comes last. It comes from the page, so it's shown as plain text in a box marked untrusted, and nothing in it is run.

The numbers match the outlines on the page. Text with no box on the page, such as a comment, a meta tag or an element with `display:none`, gets an entry and no outline. Remove the outlines takes them off the page, and Scan again checks it again.

## How it differs from a rendered scan

- It reads the page in your browser, at your window's size and signed in as you are, so it sees what you see. A rendered scan loads the page fresh at 1280 by 800.
- It checks the page's own document. Frames aren't checked.
- A rendered scan compares the page with the HTML the server sent, to catch text a script took out before anyone could see it. The extension never fetches anything, so it can't.
- It doesn't make the markdown an agent would read, so it can't say whether a piece reaches one.
- Where a rendered scan reaches the bottom of a page, it waits for the network to go quiet in case more loads. The extension can't see the network and waits a moment instead.
- Its markup checks read the live page, after the page's scripts ran, where loupe's markup scan reads the HTML as sent. Whether an aria-hidden element sits inside a hidden one is decided from the browser's computed style.

## Permissions and privacy

It asks Chrome for `activeTab` and `scripting` and nothing else: no host permissions, no background script and no storage. It reads only the tab you clicked its button on, sends nothing anywhere and keeps nothing. [Extension privacy](extension-privacy.md) has the details.
