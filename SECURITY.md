# Security policy

Report a security problem privately through GitHub: [open a private report](https://github.com/devfrankduah/loupe/security/advisories/new). Please don't open a public issue for it, and don't paste a Bright Data token or Browser API endpoint into the report, even an expired one.

[docs/threat-model.md](docs/threat-model.md) says what loupe defends against and what it leaves to you, and [docs/security-review.md](docs/security-review.md) what the last review checked.

## Supported versions

| Version | Gets security fixes |
| --- | --- |
| The [latest release](https://github.com/devfrankduah/loupe/releases/latest) | Yes |
| Any before it | No. Upgrade to the latest release. |

A fix ships in a new release of the latest version and on `main`. There's no long-term branch for an older version.

## After you report

You'll hear within 3 days that the report arrived, and within 7 whether the problem is confirmed and how severe it looks. A confirmed high or critical problem gets a fix within 30 days, and any other within 90. If one will take longer, you'll hear why and by when. The fix ships with a GitHub security advisory, crediting you if you want, and a CVE where the problem warrants one.

## In scope

- Reaching a private address. loupe fetches public addresses only, a rendered scan's requests included, unless it was run with `--allow-private-addresses` or `allow_private=True`. A page or a tool call that gets it to reach this machine or a private network is a vulnerability.
- Tool calls that change the server. A call to `fetch_page` or `scan_page` that changes what `loupe mcp` was started with, such as its mode or whether it obeys robots.txt, is in scope.
- Endpoint redaction. `BRIGHTDATA_BROWSER_WSS` carries a Browser API password. Any way the endpoint, or a piece of it (the host, username, zone, password or query), ends up in the terminal, an error message, a log or a results file is a vulnerability. The same goes for the API token.
- Terminal escaping. Page text in the terminal summary has its control and direction-changing characters shown as escapes. A page that gets an escape sequence or a bidirectional override through to your terminal is in scope.
- Hostile pages tampering with the checks. The rendered checks run in an isolated JavaScript world so a page's scripts can't patch the browser functions they rely on. A page that makes hidden text look visible to loupe, stops or misleads the inline-style trace, or reaches into the isolated world is in scope.
- The report page. `loupe report` escapes all page text into HTML and sets a Content-Security-Policy that allows no scripts. Text from a scanned page that runs as script or breaks out of its element on the report page is in scope.
- Other outputs. The Markdown job summary, `loupe log export`'s CSV and SARIF all carry text a page chose. Text that becomes markup in the summary, a formula in the CSV, or anything but a string in SARIF is in scope, and so is a way to make loupe write through a symbolic link at a path it's given.
- Holding loupe up. [docs/threat-model.md](docs/threat-model.md) lists the limits on what a page or a tool's result can cost. One that keeps a scan or `loupe mcp` busy past them, or makes it use memory far out of proportion to its size, is in scope.
- Releases. The release and image workflows build only a commit on `main`, and only when a release is published. A way to have them build anything else, or to publish without them, is in scope.

## Out of scope

- Hidden text loupe misses, or text it flags that people can see. Those are bugs in the checks, so use the [false positive or missed hidden text](https://github.com/devfrankduah/loupe/issues/new?template=hidden-text.yml) form.
- Problems in Bright Data's services, Playwright or Chromium themselves. Report those to their maintainers.
