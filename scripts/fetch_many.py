#!/usr/bin/env python3
"""Fetch many pages through a running sharp-search server and save each one whole, as Markdown.

Start the server once (make serve), then fetch as many addresses as you like without starting a container for each:
  scripts/fetch_many.py --out pages https://www.reddit.com/r/codex/new/?since=24h https://www.reddit.com/user/spez/
  scripts/fetch_many.py --out pages - < addresses.txt

Each page is saved as <out>/<name from its address>.md, a long page joined from every chunk, and a line OK or FAIL is printed per
address. Pages are fetched 4 at a time, the server's own limit. Needs only Python 3.
"""

import argparse
import hashlib
import json
import re
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

CONTINUE = re.compile(r"\n\n\[Characters \d+-(\d+) of \d+\. Use offset=\d+ to continue\]$")


def call(server, url, offset):
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "fetch", "arguments": {"url": url, "offset": offset}}}
    request = urllib.request.Request(server, json.dumps(message).encode(), {"content-type": "application/json", "accept": "application/json, text/event-stream"})
    # A Reddit thread with every hidden comment can take a few minutes.
    with urllib.request.urlopen(request, timeout=300) as response:
        answer = json.load(response)
    if "error" in answer:
        raise RuntimeError(answer["error"].get("message"))
    result = answer["result"]
    text = "".join(part.get("text", "") for part in result.get("content", []))
    if result.get("isError"):
        raise RuntimeError(text)
    return text


def whole(server, url):
    """The page from every chunk the server splits it into."""
    text, offset = "", 0
    while True:
        part = call(server, url, offset)
        found = CONTINUE.search(part)
        text += part[:found.start()] if found else part
        if not found:
            return text
        offset = int(found.group(1))


def name_of(url):
    name = re.sub(r"[^a-z0-9]+", "-", re.sub(r"^https?://(www\.|old\.)?", "", url.lower())).strip("-")
    # Long addresses keep their start and a hash of the rest, so two of them don't end up with one name.
    return name if len(name) <= 80 else f"{name[:71]}-{hashlib.sha1(name.encode()).hexdigest()[:8]}"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("urls", nargs="+", help="addresses, or - to read them from stdin, one a line")
    parser.add_argument("--out", default="pages", help="folder for the pages (default: pages)")
    parser.add_argument("--server", default="http://localhost:8080/mcp", help="the server's MCP address")
    parser.add_argument("--workers", type=int, default=4)
    options = parser.parse_args()
    urls = [line.strip() for line in sys.stdin if line.strip() and not line.startswith("#")] if options.urls == ["-"] else options.urls
    out = Path(options.out)
    out.mkdir(parents=True, exist_ok=True)
    names = [name_of(url) for url in urls]

    def one(numbered):
        n, url = numbered
        try:
            text = whole(options.server, url)
        except Exception as error:
            return f"FAIL {url}\n   {error}"
        # The same address fetched again replaces its file; different addresses never share one.
        path = out / f"{name_of(url)}{f'-{n}' if names.count(name_of(url)) > 1 else ''}.md"
        path.write_text(text)
        return f"OK   {len(text)} chars {url} -> {path}"

    failed = 0
    with ThreadPoolExecutor(options.workers) as pool:
        for line in pool.map(one, enumerate(urls, 1)):
            failed += line.startswith("FAIL")
            print(line, flush=True)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
