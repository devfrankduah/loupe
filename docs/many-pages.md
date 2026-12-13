# Scan many pages

Give loupe several URLs, or a file of them:

```
loupe https://devfrankduah.github.io/loupe/test-page/ https://devfrankduah.github.io/loupe/animated-page/
loupe --urls-file urls.txt
some-crawler | loupe --urls-file -
```

A URLs file has one URL per line, and a line holding two is refused as an invalid URL, since a URL can't have a space in it. Blank lines and lines starting with `#` are skipped, and `-` reads the list from standard input. URLs given on the command line come first, then the file's. Each URL is scanned once, in the order given; repeats are left out, with a note on stderr saying how many.

After the last page, loupe prints a summary table:

```
Summary of 2 pages:
  result        hidden  instructions  instructions in markdown  url
  instructions       7             3                         2  https://devfrankduah.github.io/loupe/test-page/
  hidden text        8             0                         0  https://devfrankduah.github.io/loupe/animated-page/
loupe: exit 1: 1 page with hidden text worded like instructions to an AI (--fail-on instructions)
```

`result` is `instructions` when some hidden text is worded like an instruction to an AI, `hidden text` when there's hidden text but none of it is, and `clean` when there's none. A page that wasn't scanned shows why instead: `blocked`, `robots.txt`, `not fetched` or `not loaded`. `hidden` counts every piece of hidden text, `instructions` the pieces worded like instructions, and the next column how many of those reach the markdown (`-` when no markdown was compared). The last line is on stderr, and appears only when the exit code isn't 0.

With `--json`, loupe prints a JSON array with one object per page in the same order, and no table. [json.md](json.md) describes it. To keep the text output and save the JSON too, use `--json-output results.json`.

## From a sitemap

`--sitemap URL` scans the pages a site's sitemap lists:

```
loupe --sitemap https://example.com/sitemap.xml
loupe --sitemap https://example.com/sitemap.xml --sitemap-limit 200 --render
```

loupe reads the sitemap as [the sitemaps protocol](https://www.sitemaps.org/protocol.html) describes it: XML listing pages, XML listing further sitemaps, which loupe follows one level down, or plain text with one URL a line. It keeps only the pages on the sitemap's own host, the same name and port, each once, in the order listed, and scans up to `--sitemap-limit` of them, 50 unless you say otherwise. It reads at most 20 sitemap files a run. A line on stderr says how many pages it's scanning and what it left out: pages past the limit, sitemaps it didn't get to, and entries on other hosts or that aren't URLs it would request. URLs given on the command line or in `--urls-file` come first, and a page listed twice is scanned once.

The sitemap is fetched under the same rules as a page: robots.txt and its Crawl-delay, public addresses only unless you add `--allow-private-addresses`, a 10 MB and 60-second limit, and redirects only on its own host. loupe fetches it from your machine whatever the backend, then scans the pages with the backend you chose. Pages are scanned one at a time, so a site never has two requests from loupe open at once, and on the local backend the Crawl-delay holds between the sitemap and the first page too.

A sitemap that declares a document type is refused, since a sitemap has no use for one, whatever encoding it's in: the XML parser refuses it where the document type starts, before any entity declared in it can expand. So is XML that isn't well-formed, a root element other than `<urlset>` or `<sitemapindex>`, and a sitemap compressed as a `.gz` file. When loupe can't read the sitemap, it says why on stderr and exits 2 without scanning anything.

## Exit codes

One exit code covers the whole run. It's 2 if any page couldn't be scanned in full, 1 if every page was scanned and at least one had a finding `--fail-on` counts, and 0 otherwise. The README's [exit codes](https://github.com/devfrankduah/loupe#exit-codes) section has the details.

## How loupe treats each site

On the local backend loupe scans one page at a time, so it never has two requests open to a site at once. It reads each site's robots.txt once per run and obeys it. Between pages on the same site it waits out any Crawl-delay, up to 30 seconds. A site that asks for a longer delay gets its first page scanned, and every later page from it is reported as stopped by robots.txt, so scan the rest in later runs. `--ignore-robots` skips robots.txt and Crawl-delay, but not the one page at a time, and is only for pages you own or have permission to scan.

With `--render`, robots.txt and Crawl-delay are checked the same way before the browser loads each page. The browser then loads the page's images, styles and scripts the way any browser does, so one rendered page can mean several requests to the site at once.

On the Bright Data backend the requests go out through Bright Data's network. loupe doesn't read robots.txt there, and still scans one page at a time.

## From Python

A `Scanner` does the same per-site bookkeeping across pages: one robots.txt per site, Crawl-delay waits, and one browser when rendering. See [python.md](python.md#several-pages).
