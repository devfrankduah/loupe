# Chrome Web Store listing

The [browser extension](extension.md) isn't in the Chrome Web Store yet. This page holds what a listing asks for, ready to paste into the store's developer dashboard, and the steps to submit it. Publishing needs a developer account and a one-time registration fee, so it's for the project's owner to do.

## The package

Build the zip from the release you're listing, in a clone at that release's tag:

```bash
python3 scripts/build_extension.py --zip
```

That writes `dist/loupe-extension-VERSION.zip`, with the package's version in its manifest. It's built without the extra host permission the tests add, so it asks for `activeTab` and `scripting` and nothing else. Upload it under Package.

## Store listing

**Name:** loupe. The store takes it from the manifest.

**Summary:** the store takes it from the manifest's `description`, which it limits to 132 characters:

> Shows text on a page that people can't see but an AI agent reading the page would.

**Description:**

> loupe shows the text on a web page that people can't see but an AI agent reading the page would: white text on a white background, text moved off the screen or shrunk to nothing, text hidden by CSS, and comments, alt text and meta tags that an agent reads and a person never sees.
>
> Click its button on a page. loupe scrolls through the page one screen at a time, then lists each piece of hidden text it found and draws a numbered outline round each one that has a box on the page. It marks any piece worded like an instruction to an AI, such as one telling an assistant to ignore what you asked for. Text that a cookie wall or a dialog covers wherever the page scrolls gets a list of its own, since you can read it by closing the banner but an agent gets it either way.
>
> Save the report keeps the scan as one HTML file in your downloads. It runs no scripts and loads nothing, and it shows the text it quotes as plain text.
>
> loupe reads only the tab you click it on, and only when you click it. It sends nothing anywhere, keeps nothing, and asks for no access to your sites. It's open source under the MIT licence, and its checks are the ones loupe's command line scanner runs on a rendered page, from the Python package loupe-scan.

**Category:** Developer Tools.

**Language:** English.

**Images:** `python3 scripts/build_store_images.py` makes them in `dist/store/`, from loupe's own [test page](https://devfrankduah.github.io/loupe/test-page/) and its [under-overlay canary page](harness/under-overlay/ground-truth.md), served on 127.0.0.1 to a browser with a new, empty profile. It needs the `render` extra and Playwright's Chromium, as rendered scans do. It checks each image's size before writing it.

| File | Where it goes |
|---|---|
| `store-icon-128.png` | Store icon. The 96 pixel artwork has 16 clear pixels round it, as the store asks. |
| `screenshot-1-what-it-found.png` | Screenshot: the test page with its outlines and the popup's counts |
| `screenshot-2-each-piece.png` | Screenshot: the popup's numbered list of pieces |
| `screenshot-3-under-an-overlay.png` | Screenshot: text a box fixed over the page covers, listed on its own |
| `screenshot-4-saved-report.png` | Screenshot: the saved report |
| `small-promo-tile-440x280.png` | Small promo tile |

**Homepage URL:** https://github.com/devfrankduah/loupe

**Support URL:** https://github.com/devfrankduah/loupe/issues

**Mature content:** off.

## Privacy practices

**Single purpose:**

> Shows the user the text on the page in front of them that people can't see but an AI agent reading the page would.

**Permission justification, `activeTab`:**

> loupe reads the page and takes screenshots of the visible tab to check whether letters show against a picture or part of an instruction is covered. It compares the pictures in memory and discards them. activeTab gives it the tab where the user clicked its button, only that tab and only until the user leaves the page, so the extension asks for no host permissions and can't read any other site.

**Permission justification, `scripting`:**

> loupe runs its own checking script, which ships in the package, in that tab: it reads the page's text and styles, briefly hides and restores letters to see which pixels they change, and draws numbered outlines round what it finds. It runs nothing fetched from the network.

**Remote code:** No, I am not using remote code. Every script is a file in the package, and the popup's Content-Security-Policy, `script-src 'self'`, lets it load no other.

**Data usage:** tick Website content, and no other kind. The store asks extensions to disclose data they handle even when it's only processed on the user's device, and loupe checks the page's text and screenshots there. It sends none of it anywhere and keeps none of it, which is what the privacy page says. Then tick the three statements: the data isn't sold to third parties, isn't used or passed on for purposes unrelated to the item's single purpose, and isn't used to decide creditworthiness or for lending.

**Privacy policy URL:** https://devfrankduah.github.io/loupe/extension-privacy.html, the published copy of [Extension privacy](extension-privacy.md).

## Distribution

Free, public, in every region the store offers.

## Submitting it

1. Register as a Chrome Web Store developer with the account that will own the listing. It's a one-time fee, and the account's email can't be changed later.
2. Build the zip and the images from the release you're listing, as above, and look through the images.
3. In the dashboard, add a new item and upload the zip.
4. Fill in Store listing and Privacy practices from this page, and set Distribution.
5. Submit it for review. Once it's published, change the line in [extension.md](extension.md) that says the extension isn't in the store, and link the listing.

Each later version needs a new zip with a higher version, which the build takes from the package, so a listing update follows a release.
