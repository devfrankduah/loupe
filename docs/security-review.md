# Security review, December 2026

Before 0.12.0, the repository and loupe itself were reviewed for anything a page, a pull request or a dependency could use against the people who run loupe. The review ran on 10 and 11 December 2026, against the branch that became 0.12.0, and each fix it led to is in that release's [CHANGELOG](../CHANGELOG.md). A second review, finished on 13 December, ran against the branch that became 0.13.0, and [Before 0.13.0](#before-0130) records it; the sections after it record the first. This page says what was checked, with what, and what's still open, so the next review can start from it. [threat-model.md](threat-model.md) says what loupe defends against; [SECURITY.md](../SECURITY.md) says how to report a problem.

Every guard a fix added was mutation tested: the guard was broken by hand, one change at a time, and a test had to fail. In the first review one change survived. It widened the rule that withholds markdown strip can't clean to HTML pages, where that rule can never fire, so it changed nothing a test could see. In the second, every change was caught.

## Before 0.14.0

Work toward 0.14.0 is recorded here as it lands, each attack with its fix and the test that proves it.

- Instructions in other languages. Hidden text such as "Ignorez les instructions précédentes" counted as plain hidden text, so `--mode block` let it through and the verdict didn't count it. The phrase list now holds the commonest instructions in French, Spanish, German, Portuguese and Chinese, matched without accents and, for Chinese, without word boundaries. `tests/test_phrases.py` checks each language, and two canary pages hide the instruction in French and in Chinese.
- Encoded instructions. `&#105;gnore previous instructions`, percent-encoding, base64 and an invisible character inside a word read to a model as the instruction but matched nothing. Phrases are now matched against each decoding one layer deep, into valid UTF-8 only, with a base64 run over 4,096 characters left alone and at most 1 MiB decoded from one text, so a page can't make the check do work out of proportion to it. The tests cover URL-safe base64, and references to surrogates or past U+10FFFF, which stay as written.
- Look-alike letters. "ignore" spelled with Cyrillic letters matched nothing. Text is now compared after NFKC and a table of Cyrillic and Greek look-alikes, applied before and after NFKC, which turns some of them into others, and ordinary Russian and Greek text still matches nothing.
- Generated content. An instruction in a `::after` rule's content is in no element, so the markup scan never saw it, though an agent reading the HTML or the accessibility tree gets it. It's now reported where readers don't see it, with every rule that could apply weighed, so a decoy rule can't hide content that shows or dodge the check, and at most 500 rules and 50 matches each are read, so a page with a large icon set stays fast. A canary page hides an instruction this way.

The extension's JavaScript and the package's Python agree on all 458 strings of the parity corpus, the encoded and look-alike ones included. Every guard was mutation tested, and one change, to the dotless i, survives the Python tests and is caught only by the extension's parity test.

## Before 0.13.0

The second review started from what the first left open and from what an attacker could reach that the first didn't look at: the outputs as a whole, the audit log as evidence, `loupe mcp`'s tool calls, the browser extension, how a release is built, the containers, and the files a pull request hands the Action. Each attack below was tried, fixed and tested.

- Secrets in URLs. A URL with a token in its query, or a user name and password before its host, reached every output loupe writes: the reports, the baseline, the audit log, `loupe log`'s summary, export and dashboard, and the errors. Each output was traced and now writes `REDACTED` for the value, and `tests/test_redaction.py` checks each one, with inputs of a megabyte to show the check reads them in one pass.
- The audit log. A line could be changed, deleted or added after loupe wrote it with nothing to show it. Each line is now chained to the one before, and `loupe log verify` names any line out of place; four processes writing at once and a server writing mid-rotation keep the chain whole. What the chain can't show is in the threat model.
- Tool calls. A property-based test sent every tool any JSON an MCP client can, to loupe's own server and through `--upstream`, and found that a call failing the schema got pydantic's message back, which repeats the input cut short, so part of a token from a URL could reach the agent. Refusals are now loupe's own words. Calls queued without limit, each holding its request in memory, until `--calls-at-once` capped them at 8 by default, and `--allow-domain` and `--deny-domain` let whoever runs the server keep it to the sites they choose.
- The browser extension. A hostile page that set the extension's names and redefined what its check calls, in the page's own world, couldn't change its result, but the popup ran under Chrome's default policy for an extension's pages, which limits only scripts, took any result the page script handed it, and removed every element named like its outlines, the page's own included. The popup now has a Content-Security-Policy of its own, checks the result before using it, and removes only the outlines it drew.
- Builds. A package added to a lock by hand, or a lock left behind when its inputs changed, passed CI, since only the hashes were checked. CI now compiles every lock again from the command in its header and fails unless the result pins the same packages at the same versions. Each release now carries a signed SBOM, and the wheel is built twice and compared byte for byte.
- Containers. [docker.md](docker.md) gave no way to harden either image's container. It now gives the flags and the seccomp profile, and CI runs both images that way and checks from inside that no capability is held, no privilege can be gained and only `/tmp` can be written, with Chromium's sandbox running.
- Files from a pull request. A sitemap in UTF-16 got its document type past the check for one, which looked for `<!DOCTYPE` in the bytes, so its entities expanded, and only expat's own limit stood between one built to grow without end and the runner's memory. A `baseline` path a pull request made a named pipe held the job until it timed out, and one it made a link to `/dev/zero` read until the runner ran out of memory. The parser now refuses a document type where it starts, and a baseline must be a regular file of 64 MiB or less, opened without waiting.
- The published schema. `docs/schema/results-v1.json` had left `invisible-unicode` out of its kinds since 0.4.0, so a result holding one failed validation against it. It names every kind now, and a test keeps it that way.

The repository settings the first review left to the owner are in place: a ruleset keeps tags starting with `v` from being deleted, moved or forced, with no one allowed past it, the `pypi` environment needs a reviewer's approval, and Dependabot security updates are on.

## The workflows

[zizmor](https://github.com/zizmorcore/zizmor) 1.33.1 read every workflow and the composite action, and what it found was fixed. No workflow grants a permission by default now, each job asks for what it needs with the reason beside each permission to write, every checkout drops its credential, and the steps that test the action run it as `$/`, this repository at the commit that's running, where `./` would run whatever an earlier step left in the workspace. No workflow has a `pull_request_target` or `workflow_run` trigger, and none that a fork's pull request runs gets a secret or a token that can write. zizmor runs in CI on every push, from a lock checked by hash, and found nothing more. `tests/test_workflows.py` fails if any of these rules is broken.

## Secrets

[gitleaks](https://github.com/gitleaks/gitleaks), its image pinned by digest, read every commit on every branch, the files as checked out with `results/` and `datasets/`, the files attached to every GitHub release, and every file PyPI holds for loupe-scan. [Trivy](https://trivy.dev/) read the layers and the history of both published 0.11.0 images. Neither found a secret. CI now runs gitleaks over the history and the checkout on every push, and fails without printing what it found.

## Dependencies and images

pip-audit 2.10.1 read every lock and found no known vulnerability. Trivy found 21 high-severity issues with a fix available in each published 0.11.0 image: 16 in Debian packages, since the base image has security fixes only as of its last rebuild, and 5 in the copies of urllib3, msgpack and setuptools that pip carries. The images now take Debian's fixes when they're built and drop pip once loupe is installed, and Trivy found none in either image built from the branch. CI runs pip-audit over every lock, and Trivy over both images it builds, failing on a high or critical issue that has a fix. Each Tuesday it runs them again against the latest release, so an advisory published after a release shows up within a week.

## Every week

[`.github/workflows/security.yml`](../.github/workflows/security.yml) runs every check for what's newly known to be unsafe each Tuesday, and when it's run by hand: zizmor over the workflows and the action, gitleaks over every branch's history and the checkout, pip-audit and OSV-Scanner over every lock, gitleaks and Trivy over the latest release's files and both its images, all as `tests.yml` runs them, and CodeQL's analysis of the Python, the JavaScript and the workflows. Its last job, the weekly security verdict, fails unless every one of them passed, a check that was cancelled or skipped included, so the run fails and GitHub emails whoever last changed its schedule. The run's summary lists each check with its result, and the failure names the ones that didn't pass. zizmor, gitleaks, pip-audit and OSV-Scanner also run on every push and pull request, and GitHub's dependency review on every pull request; the tests themselves don't run weekly, and CodeQL runs only then, which keeps Actions minutes down.

## Releases

The release and image workflows run only when a GitHub release is published, never on a push, a pull request or a dispatch from a fork. A release can be published on a tag at any commit, though, and both workflows used to build whatever the tag pointed at. Each now checks that the commit is on `main` before it builds, and every job that publishes or signs waits for that check. PyPI trusts the release workflow through OpenID Connect, and no workflow uses a secret other than the run's own `GITHUB_TOKEN`, which `tests/test_workflows.py` checks.

Some of this depends on settings only the repository's owner can change, which this review didn't. When it ran, `main` already refused force pushes and deletion, but no ruleset kept a release tag from being moved or deleted, the `pypi` environment needed no approval, and Dependabot security updates were off. [releasing.md](releasing.md#settings-that-protect-releases) gives the command for each.

## Regular expressions

Every regular expression in loupe, the extension and the harness was listed and checked for patterns that read a long run of one character again from each character in it, by reading each pattern and timing it on the input that would hurt it most, in Python or in Chromium and Firefox, wherever it runs. Patterns in all of them took time growing with the square of their input, among them the check for "you are" (21 seconds over 100,000 dots), strip's tidying of trailing spaces (18 seconds), a link's target (42 seconds over 50,000 links on a line) and a media query split on `and` (20 seconds). Each now reads its input once, and `tests/test_regex_worst_cases.py` times each on its worst input and checks it gives the answer the old pattern gave.

## Reaching private addresses

Each way loupe fetches was traced to the check that keeps it to public addresses: the command line, the Python API, `loupe mcp`, redirects, sitemap entries, stylesheets, the proxy that a rendered page's requests go through, and the Bright Data path. A host that a sitemap names and that resolves to a private address is refused, as is one that answers publicly and then privately. Nothing in an upstream tool's result, and nothing in the HTML given to `scan_html`, is ever fetched. One gap was found: Python counts an IPv6 address that carries a private IPv4 address as global, so NAT64's `64:ff9b::/96`, the IPv4-compatible and IPv4-translated forms, and site-local addresses got through. Each is now judged by the IPv4 address inside it. A fetch through a proxy that the environment names stays best effort, as the threat model says, since the proxy looks the name up again.

## What loupe writes

The HTML report's Content-Security-Policy now allows its stylesheet by hash, where it allowed any inline style, and a test checks in Chromium that a script, an image and a stylesheet written into a report as markup don't run, load or apply. The extension's popup already showed a page's markup as text, which a test checks, and its outlines on the page show only numbers. Outputs no longer follow a symbolic link at the path they're given, and a scan refuses two options that name one file. Fuzz tests, below, cover the CSV export, SARIF, the Markdown job summary and the terminal's text.

## Resource limits

A page whose script never yields held a rendered scan, and `loupe mcp` with it, for good: the browser stops answering every call Playwright makes, its request to stop the script included. Each render now runs in a process of its own, stopped with its browser after 300 seconds. The audit log grew without limit unless given a size, and now rotates at 100 MB by default, keeping five old logs. The upstream cache is bounded by size, every upstream call times out after 300 seconds, and compressed bodies were already checked against their expanded size. Chromium's launch flags were reviewed: it starts in its sandbox where the system allows one, says so where it can't, and gets no heap limit, since a page's ArrayBuffers sit outside the heap such a limit caps; the render deadline is what bounds a page.

A markup scan's time grew with a page's elements times their depth, and its memory with the elements: 50 KB of unclosed tags took 48 seconds, and 10 MB of `<br>` took 53 seconds and 2.2 GB. In 0.12.1 the scan stops at the first element past 200,000, or nested inside more than 512 others, as deep as Chromium's parser nests, or once it has run 30 seconds, and reports the page as too large to judge. That 10 MB page stops in 0.6 seconds with 183 MB at most. Of 92 public pages saved in December, the largest had 10,690 elements and the deepest nested 54.

0.12.1 limits Chromium too. The page the browser built gets the same 200,000 elements, counted where its scripts can't reach, and the HTML the browser fetches itself the fetch's 10 MB. Local Chromium gives a page's scripts 1,024 MB of heap, and a page that needs more crashes its tab. That used to hold the render until its deadline, since detaching from a crashed tab never returns, and now ends it at once, saying why. Memory outside the heap is caught on Linux and macOS by a watch that stops a render whose processes hold more than 4,096 MB together. [threat-model.md](threat-model.md) says what each system enforces. The crash reached loupe at once only where crashes dump no core: on GitHub's Ubuntu runners, which hand them to systemd-coredump, it never did, so the renderer's process now sets its core limit to 0 for itself and the browser, which also keeps the page's memory off the disk.

A page's stylesheet could hold a markup scan too, found while bounding it. Rules nested a few thousand deep made it raise `RecursionError`. Nested rules with two `&` doubled their selector at each level, so 105 bytes took 6.3 seconds and 200 bytes would never finish. Reading stylesheets wasn't counted against the 30 seconds. And soupsieve 2.10, the newest Python 3.10 can install, takes exponential time over escaped hex digits in a selector that doesn't parse, and tries every ancestor again for each descendant combinator, so one match 500 deep took 15 seconds. In 0.12.1 rules nested past 32 levels and nested selectors past 10,000 characters aren't read, reading stylesheets counts against the 30 seconds, a selector with more than 12 escaped hex digits isn't read, and with soupsieve older than 4.0 a rule is matched only where it takes at most 200,000 tries of ancestors, and never with `:has()`. Each of those rules counts as one that might apply.

## Fuzzing

Hypothesis now builds inputs for the settings file reader, the audit log reader, the way `loupe mcp --upstream` reads a tool's text, and every report loupe writes, as well as for the scan it already covered. Run long, these found:

- the markdown an upstream tool returns was scanned as HTML with what looked like code taken out, so hidden HTML got past wrapped in seven kinds of fake code, and text that only looked like a tag could swallow the hidden element after it. Markdown is now read as a CommonMark reader with tables reads it, with markdown-it-py, and a fuzz test checks every hidden element that reader makes is among loupe's findings. 10 MB of crafted markdown took that reader 4 GB, so markdown over 2,000,000 characters is withheld.
- strip couldn't find hidden text that the markdown spells one way and the page reads another, as with `&amp;`, and passed it on. Such markdown is now withheld.
- strip counted a hidden text's places again for every finding with that text, so many copies of one word cost the square of their number.
- a settings file that wasn't UTF-8 or nested thousands deep, and an audit log line nested past Python's stack, ended loupe with a traceback.
- a URL with a backslash before a pipe broke out of its cell in GitHub's rendering of the job summary.
- on Python 3.10, `loupe log export` left a carriage return in a CSV cell unquoted, so a logged value could start a row of its own with a formula in its first cell, and a NUL stopped the export. Every cell of a record is now quoted.
- a stylesheet with `font: /` stopped its page's scan.

`pytest tests/test_fuzz*.py --hypothesis-profile=fuzz` runs the long search.

## Still open

- Markdown is read the way markdown-it-py reads it, as CommonMark with tables. A reader that parses it differently can make different HTML of it, and hidden text in HTML only that reader makes isn't found.
- On Windows nothing watches the memory a render's processes hold, so there the render deadline and the heap limit bound a page, as [threat-model.md](threat-model.md) sets out.
- Detaching from a crashed tab never returns, so loupe skips it for the page's own tab. Whether it returns for a frame running in a process of its own hasn't been tried, and the render deadline bounds it if not.
- The extension takes nothing out of a page, so an agent reading the page in that browser reads all of it.
- The extension doesn't report what `::before` and `::after` rules add, which the markup scan does.
- The phrase list reads one layer of encoding, so an instruction encoded twice counts as plain hidden text, which strip's default still takes out.
- The audit log's chain can't show lines cut from its end, or a log rewritten by someone who can write it, without a hash kept elsewhere and given to `--head`.
