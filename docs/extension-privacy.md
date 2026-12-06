# Extension privacy

The loupe browser extension collects no data.

- It reads the page in the tab you clicked its button on, inside your browser, and only when you click it.
- It sends nothing to loupe's author or to anyone else. It makes no network requests at all; the tests check its files for network calls and watch what its popup requests.
- It stores nothing. There's no history, no settings file and no cookie. What it found stays in the popup until you close it, and in outlines on the page until you remove them or leave the page.
- It asks Chrome for two permissions. `activeTab` gives it the tab you clicked it on, until you leave that page, and `scripting` lets it run its checks there. It can't read any other site.

While it checks a page it scrolls through it, which can make the page load images or more content just as scrolling would, and then it scrolls back. The outlines it adds are part of the page, so the page's own scripts could see them.

Questions about this go to the [issue tracker](https://github.com/devfrankduah/loupe/issues), or for a security problem, to the address in [SECURITY.md](https://github.com/devfrankduah/loupe/blob/main/SECURITY.md).
