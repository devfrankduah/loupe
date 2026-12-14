# Scanning through Bright Data

Sites that turn automated visitors away, and long lists of pages, can be scanned through Bright Data rather than from your own machine.

On the local backend every request comes from your machine, so a site that turns automated visitors away turns loupe away too. loupe says so when that happens, with a link to the README's section on it. Bright Data gets past most of those blocks, and it suits long lists of pages, since the requests go out from Bright Data's network. It needs a Bright Data account, and Bright Data charges for what you use.

Through Bright Data, loupe fetches the HTML with Web Unlocker and the markdown with the Fetch API, the same two requests Bright Data's own agent tools make, so the markdown is the one those tools hand a model. A rendered scan runs in a remote browser through the Browser API.

loupe reads two values from the environment. With either one set, loupe uses Bright Data unless you pass `--backend local`. Markup scans and the markdown need the API token. Rendered scans in the Browser API need its endpoint; with only the token set, `--render` loads pages in local Chromium and still gets the markdown from Bright Data.

To get an API token (Bright Data's guide: [Authentication](https://docs.brightdata.com/api-reference/authentication)):

1. Sign in to the Bright Data control panel and open Account settings.
2. Click Add API key, set the user, permissions and expiry date, and click Save.
3. Copy the key. It's shown only once.

To get the Browser API endpoint (Bright Data's guide: [Create your first Browser API](https://docs.brightdata.com/products/scraping-browser/quickstart)):

1. In the control panel, open Web Access, click Create API and choose Browser API.
2. Name the zone and click Add API.
3. Open the zone's Overview tab, which shows its connection details, and copy the URL that starts with `wss://`.

Put both in a file named `.env` in the folder you run loupe from, each value in single quotes:

```
BRIGHTDATA_API_TOKEN='your API token'
BRIGHTDATA_BROWSER_WSS='your Browser API endpoint'
```

The endpoint contains the zone's password. Never commit it, and never paste it anywhere else, such as an issue, a chat or a log. Treat the token the same way. In a clone of this repository, `.gitignore` already excludes `.env`. In your own project, add it to yours.

loupe doesn't read `.env` itself. Load it in each new terminal before running loupe:

```
set -a; source .env; set +a
loupe --render https://devfrankduah.github.io/loupe/test-page/
```
