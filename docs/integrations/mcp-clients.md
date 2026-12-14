# loupe with an MCP client

`loupe mcp` gives any MCP client that starts a local server over stdio a `fetch_page` tool that reads pages through loupe. This guide sets it up, picks its settings, and checks it's doing its job. [mcp.md](../mcp.md) is the reference for every option.

## Set it up

Install loupe with Chromium, so the server can render the pages that need it:

```
python3 -m venv ~/loupe-env
~/loupe-env/bin/pip install 'loupe-scan[mcp,render]'
~/loupe-env/bin/playwright install chromium
```

Then add the server to your client with the full path to `loupe`, as [mcp.md](../mcp.md#claude-code) shows for Claude Code and Claude Desktop. For Claude Code:

```
claude mcp add --transport stdio loupe -- ~/loupe-env/bin/loupe mcp --audit-log ~/loupe-audit.jsonl
```

If the agent has another way to fetch pages, such as a built-in web tool, turn that off or tell it to use `fetch_page`, since loupe checks only what goes through it.

## Pick the settings

- **What happens to hidden text.** The default, `--mode strip`, takes every piece out and returns the rest. `--mode block` withholds the whole page when its hidden text reads like instructions to an AI, for an agent whose mistakes are expensive. `--mode flag` hands the page over unchanged, so keep it for looking at pages, not for an agent acting on them.
- **How much to take out.** `--strip hidden`, the default, takes out all hidden text. `--strip instructions` leaves in hidden text that isn't worded like an instruction, such as alt text, and with it whatever manipulation the phrase list misses.
- **Which scan.** The default, `--scan auto`, renders a page in Chromium only when its markup can't settle what's hidden. `--scan markup` never opens a browser, which is faster and lighter but misses text that scripts or layout hide.
- **Where it may go.** `--allow-domain DOMAIN` keeps the agent to the sites you name, and `--deny-domain DOMAIN` keeps it off ones you don't want it reading. A page can't send the agent to your own machine or network either way.

## Keep a record

`--audit-log PATH` writes a line for every call: the page, which scan ran, the verdict, what `fetch_page` did with the markdown and where each piece it took out was, but never the hidden text or anything else the page wrote. Each line is chained to the one before, so a line taken out or changed shows.

```
loupe log summary ~/loupe-audit.jsonl
loupe log verify ~/loupe-audit.jsonl
loupe log dashboard ~/loupe-audit.jsonl -o loupe-dashboard.html
```

With `--audit-resource` as well, the server offers the log's summary as an MCP resource, `loupe://audit/summary`, so you can ask the agent's client what was fetched and stripped without opening the log. It's off unless asked for, since a client may hand the summary to its model.

## Check it's working

Ask the agent to summarise `https://devfrankduah.github.io/loupe/test-page/`. Its tool call's result starts with loupe's note, which says the page hides text worded like instructions and how many pieces were taken out, and the summary should mention none of them. Then measure it properly: `loupe bench` runs a model on loupe's canary pages with and without loupe, as [bench.md](../bench.md) describes. For a model behind Ollama:

```
~/loupe-env/bin/loupe bench --agent openai-compatible --base-url http://127.0.0.1:11434/v1 --model qwen3:4b-instruct
```

## In front of another MCP server

If your agent already reads pages through another MCP server, `loupe mcp --upstream COMMAND` sits between them and scans what that server returns, as [mcp.md](../mcp.md#in-front-of-another-mcp-server) describes. Every scan there is a markup scan, since loupe doesn't fetch the page again to render it.
