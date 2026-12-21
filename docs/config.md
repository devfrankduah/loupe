# Settings file

loupe reads settings from a file in the folder you run it from, so a project can keep its choices beside its code: `loupe.toml`, or a `[tool.loupe]` table in `pyproject.toml`. When both are there, `loupe.toml` wins. `--config PATH` reads another file instead. A file named `pyproject.toml` is read from its `[tool.loupe]` table, and any other file from its top level. loupe says on stderr which file it used.

In `pyproject.toml`:

```toml
[tool.loupe]
scan = "render"
fail-on = "hidden"

[[tool.loupe.ignore]]
kind = "meta"
reason = "Our meta descriptions are written for search engines and agents alike."

[[tool.loupe.ignore]]
url = "https://example.com/shop/*"
kind = "label-attribute"
tag = "img"
```

In `loupe.toml` the same keys sit at the top level, and each rule starts with `[[ignore]]`.

## Settings

| Key | Values | Default | Flags that win over it |
| --- | --- | --- | --- |
| `scan` | `"markup"` or `"render"` | `"markup"` | `--render`, `--no-render` |
| `fail-on` | `"instructions"`, `"hidden"` or `"never"` | `"instructions"` | `--fail-on` |
| `allow-private-addresses` | `true` or `false` | `false` | `--allow-private-addresses`, `--no-allow-private-addresses` |
| `ignore` | rules, as below | none | |
| `strip` | `"hidden"` or `"instructions"` | `"hidden"` | `loupe mcp --strip` |
| `overlay-action` | `"flag"`, `"strip"` or `"block"` | `"flag"` | `--overlay-action`, `loupe mcp --overlay-action` |

A flag on the command line always wins, so `--no-render` reads the markup only in a project whose file says `scan = "render"`. [The README's options](https://github.com/devfrankduah/loupe#options) say what each setting does.

A key loupe doesn't know, or a value it doesn't take, stops the run with exit code 2 and a message naming the file and the key, so a typo such as `fail_on` can't quietly leave a setting at its default.

## Ignore rules

Each rule leaves out the findings that match every field it gives:

| Field | A finding matches when |
| --- | --- |
| `kind` | its kind is this one, such as `meta` or `label-attribute`. [The README lists the kinds](https://github.com/devfrankduah/loupe#how-to-read-the-results). |
| `tag` | it's in an element with this tag name, in any case. |
| `url` | the page's URL matches this shell-style pattern, where `*` matches any run of characters, `/` included. |
| `text` | its text contains this, ignoring case and runs of whitespace. |
| `reason` | always: it's a note for whoever reads the file, and matches nothing by itself. |

A rule needs at least one of `kind`, `tag`, `url` or `text`, since a rule with none would leave out every finding.

A finding a rule leaves out isn't in the verdict, the counts or the JSON's `findings`, and it can't change the exit code. Each page still says how many were left out: the verdict adds a sentence, the text output a line reading `ignored by the settings file`, and the JSON has `ignored_findings`.

Keep rules narrow. A broad one, such as every comment on the site, also hides the next comment that tells an agent to do something. Rules suit hidden text you've decided is fine wherever it turns up, such as your own meta descriptions. To accept the findings a page has today and hear only about new ones, record a [baseline](baselines.md) instead.

## In the GitHub Action

The action runs loupe in the job's workspace, so once the job has checked out your repository with `actions/checkout`, a settings file there applies its ignore rules. The action's inputs set `render`, `fail-on` and `allow-private-addresses` whatever the file says. It installs Chromium only when `render` is true, so the file can't switch rendering on without it.

`loupe mcp` reads only `strip` and `overlay-action`, and only from a file named with `--config`, since it often starts in whatever folder an agent is working in. [mcp.md](mcp.md#strip-policies) says what each policy takes out, and [mcp.md](mcp.md#text-under-an-overlay) what each overlay action does. A scan with `loupe` itself reads `strip` without using it, so one file can hold both. It uses `overlay-action`: under `strip` or `block`, text under an overlay worded like an instruction counts for `fail-on` as hidden instructions do.
