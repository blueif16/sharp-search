"""Live check of the Reddit path: fetch each address with the patched fetch.py, save the text, print a summary.

Run inside the image with src/fetch.py, src/reddit.py, this file and an output folder mounted:
  docker run --rm -v "$PWD/src/fetch.py:/app/fetch.py:ro" -v "$PWD/src/reddit.py:/app/reddit.py:ro" \
    -v "$PWD/tests/reddit_live.py:/app/reddit_live.py:ro" -v "$OUT:/out" -w /app \
    --entrypoint /usr/local/searxng/.venv/bin/python ghcr.io/belluxx/sharp-search-mcp reddit_live.py NAME=URL ...
"""

import sys
import time

import fetch

for pair in sys.argv[1:]:
    name, url = pair.split("=", 1)
    started = time.time()
    try:
        page = fetch.fetch(url)
    except Exception as error:
        print(f"{name}: ERROR {error!r}")
        continue
    with open(f"/out/{name}.md", "w") as f:
        f.write(page["text"])
    lines = page["text"].splitlines()
    summary = next((line for line in lines if line.startswith("## Comments")), lines[2] if len(lines) > 2 else "")
    print(f"{name}: {len(page['text'])} chars in {time.time() - started:.1f}s; {page['url']}\n   {summary[:160]}")
