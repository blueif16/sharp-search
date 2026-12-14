<p align="center"><img src="docs/banner.svg" alt="sharp-search. Passes bot checks. No browser."></p>

<p align="center"><a href="#install">Install</a> / <a href="#comparison">Comparison</a> / <a href="#how-it-works">How it works</a></p>

A minimal, fast and light MCP server that:

- Searches the web and fetches pages
- Passes bot checks
- Needs no browser and no API keys

## Comparison

<picture>
  <source media="(max-width: 767px)" srcset="docs/bench-stacked.svg">
  <img src="docs/bench.svg" width="100%" alt="Bot-protected pages fetched, out of 64: Exa 69%, sharp-search 66%, Scrapling stealth 48%, mcp-searxng 38%, Scrapling HTTP 33%, wigolo 31%, DuckDuckGo MCP 23%, Fetch MCP 16%, open-webSearch 13%, Claude Code 13%, Playwright MCP 9%. Peak memory: Fetch MCP 94 MB, DuckDuckGo MCP 94 MB, open-webSearch 176 MB, sharp-search 235 MB, Scrapling HTTP 240 MB, Playwright MCP 773 MB, Scrapling stealth 1,226 MB, mcp-searxng 1,243 MB, wigolo 2,682 MB. Tool definition size in characters: sharp-search 974, Fetch MCP 1,161, Claude Code 2,024, Exa 2,430, open-webSearch 2,792, DuckDuckGo MCP 3,161, mcp-searxng 7,602, Playwright MCP 22,260, wigolo 36,043, Scrapling 49,861.">
</picture>

<details>
<summary>All results</summary>

| Server | Pages fetched | Search hits | Median fetch | Median search | Peak memory | Image | Tool definitions |
|---|--:|--:|--:|--:|--:|--:|--:|
| Exa <sub>hosted</sub> | 44/64 (69%) | 29/30 | 0.52 s | 0.70 s | – | – | 2,430 (2 tools) |
| **sharp-search** | **42/64 (66%)** | **30/30** | **0.95 s** | **0.92 s** | **235 MB** | **376 MB** | **974 (2 tools)** |
| Scrapling stealth <sub>headless browser</sub> | 31/64 (48%) | – | 6.68 s | – | 1,226 MB | 1,583 MB | 49,861 (17 tools) |
| mcp-searxng <sub>with FlareSolverr, headless browser</sub> | 24/64 (38%) | 29/30 | 2.42 s | 0.42 s | 1,243 MB | 1,218 MB | 7,602 (4 tools) |
| Scrapling HTTP | 21/64 (33%) | – | 0.34 s | – | 240 MB | 1,583 MB | 49,861 (17 tools) |
| wigolo <sub>headless browser</sub> | 20/64 (31%) | 7/30 | 3.67 s | 2.82 s | 2,682 MB | 2,242 MB | 36,043 (10 tools) |
| DuckDuckGo MCP | 15/64 (23%) | 0/30 | 0.22 s | 1.10 s | 94 MB | 193 MB | 3,161 (2 tools) |
| Fetch MCP | 10/64 (16%) | – | 0.48 s | – | 94 MB | 295 MB | 1,161 (1 tool) |
| open-webSearch | 8/64 (13%) | 26/30 | 0.45 s | 1.95 s | 176 MB | 598 MB | 2,792 (6 tools) |
| Claude Code <sub>built-in WebSearch and WebFetch</sub> | 8/64 (13%) | 24/30 | 2.18 s | 5.49 s | – | – | 2,024 (2 tools) |
| Playwright MCP <sub>headless browser</sub> | 6/64 (9%) | – | 0.82 s | – | 773 MB | 1,135 MB | 22,260 (25 tools) |

Search hits: queries, out of 30, with the expected page in the top 5 results.

</details>

## Install

Pull the image first (so the client doesn't time out on the first start while it downloads):

```sh
docker pull ghcr.io/belluxx/sharp-search-mcp
```

Claude Code:

```sh
claude mcp add -s user sharp-search -- docker run -i --rm --pull=always ghcr.io/belluxx/sharp-search-mcp
```

Codex:

```sh
codex mcp add sharp-search -- docker run -i --rm --pull=always ghcr.io/belluxx/sharp-search-mcp
```

Pi:

```sh
pi mcp add sharp-search --exposure direct -- docker run -i --rm --pull=always ghcr.io/belluxx/sharp-search-mcp
```

For Cursor and VS Code, in one click: [![Install in Cursor](https://cursor.com/deeplink/mcp-install-dark.svg)](https://cursor.com/install-mcp?name=sharp-search&config=eyJjb21tYW5kIjoiZG9ja2VyIiwiYXJncyI6WyJydW4iLCItaSIsIi0tcm0iLCItLXB1bGw9YWx3YXlzIiwiZ2hjci5pby9iZWxsdXh4L3NoYXJwLXNlYXJjaC1tY3AiXX0=) [![Install in VS Code](https://img.shields.io/badge/VS_Code-Install_Server-0098FF?style=flat-square&logo=visualstudiocode&logoColor=white)](https://insiders.vscode.dev/redirect/mcp/install?name=sharp-search&config=%7B%22command%22%3A%22docker%22%2C%22args%22%3A%5B%22run%22%2C%22-i%22%2C%22--rm%22%2C%22--pull%3Dalways%22%2C%22ghcr.io%2Fbelluxx%2Fsharp-search-mcp%22%5D%7D)

## How it works

![The agent calls server.py over MCP. search goes through SearXNG to search engines; fetch goes through fetch.py to websites, with bot checks solved in a Deno sandbox.](docs/how-it-works.svg)

- **search** asks a SearXNG instance inside the container, which queries several search engines at once and merges their results
- **fetch** requests the page with Safari's TLS fingerprint and returns it as Markdown
- **Bot checks**: challenge scripts run offline in happy-dom, sandboxed

## Blocked pages

A fetch sends requests as Safari. If a site blocks it, it is fetched again as the link previews
of Slack and iMessage. To skip those retries, add `--no-fallbacks`:

```sh
docker run -i --rm --pull=always ghcr.io/belluxx/sharp-search-mcp --no-fallbacks
```

## Reddit

Reddit links are read from old Reddit's JSON. Without JavaScript, the new site only sends the first 20 or so
top-level comments of a thread, and no scores.

A thread comes back with every comment under its parent, each with its author, score, time in UTC and ID. For
the comments a thread hides, this does what Reddit's own buttons do: it asks for the ones behind "load more
comments", 25 at a time, and opens every "continue this thread", until nothing is hidden. It stops after four
minutes. A thread of 13,000 comments took about two and a half in our tests.

Some comments that Reddit lists are gone when you ask for them, because they were removed or deleted. The page
counts them and lists their IDs at the end, since an archive such as Arctic Shift may still have them. Don't
expect Reddit's own comment count to match. It still counts removed comments that Reddit no longer lists
anywhere, and on some old threads it's lower than what you can read. If a comment couldn't be read at all, the
page gives its ID and the reason.

Thread links, comment links, redd.it links and the share links from the apps all work. A subreddit page (hot,
new, top, rising, also several subreddits joined with +) lists up to 100 posts with their score, comment count
and time, and links to the next page.

These are read from old Reddit too:

- A user: `/user/<name>/` lists their posts and comments, `/submitted/` only posts, `/comments/` only comments, each
  comment with the post it's on and its text. `?sort=top&t=year` works, and so does `?since=`.
- A site: `/domain/github.com/new/` lists the posts that link to it, from every subreddit.
- Subreddits: `/subreddits/search?q=claude` finds them by name and description, with member counts.
  `/r/<sub>/about/` gives one subreddit's description and sidebar.
- Posts by ID: `/by_id/1ykcbn9,1yl03y9/` gives their live scores and comment counts.

Old Reddit refuses search and wiki pages, so those are read the usual way, as the web page. A search page then gives
titles and links, but no scores.

To see only what's new, add `since` to the address: `24h`, `90m`, `2d`, `1w`, a time such as
`2026-12-13T08:00:00Z`, or seconds since 1970. `/r/codex/new/?since=24h` lists every post from the last 24
hours, and `/r/codex/top/?since=24h` lists the same posts by points. `/r/codex/comments/?since=24h` gives the
subreddit's newest comments, grouped by thread. Reddit lists only the newest 1,000 or so, which is a few hours in
a busy subreddit, so the page says how far back they reach. On a thread, `?since=24h` shows the comments from
that time on, each under the earlier comment it replies to.

Old Reddit answers link previews, so this asks as one, like the fallbacks above, and `--no-fallbacks` turns it
off. Reddit can stop answering link previews at any time, and then Reddit pages are fetched the usual way.

## Fetching many pages

To fetch a list of pages without starting a container for each, keep one server running and use
`scripts/fetch_many.py`. It needs only Python 3, fetches 4 pages at a time, joins a long page's chunks and saves each
page as Markdown:

```sh
make serve
scripts/fetch_many.py --out pages "https://www.reddit.com/r/codex/new/?since=24h" "https://www.reddit.com/user/spez/"
scripts/fetch_many.py --out pages - < addresses.txt   # one address a line
make stop
```

Behind an HTTPS proxy that re-signs TLS, give the container the proxy and its CA, and use the host's network so the
proxy on localhost is reachable:

```sh
docker run -d --rm --name sharp-search-mcp-serve --network host -e HTTPS_PROXY -e https_proxy="$HTTPS_PROXY" \
  -v /path/to/proxy-ca.crt:/ca.crt:ro -e SSL_CERT_FILE=/ca.crt -e CURL_CA_BUNDLE=/ca.crt sharp-search-mcp --http
```

## Security stuff

- fetch only connects to public IPs, including after redirects, so it can't reach localhost or your
  LAN.
- Bot-check scripts run in [happy-dom](https://github.com/capricorn86/happy-dom), inside a Deno
  sandbox with no file, process or network access + a time and memory limit.

For extra hardening:

```sh
docker run -i --rm --pull=always --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges --memory 512m ghcr.io/belluxx/sharp-search-mcp
```
