#!/usr/bin/env python3
"""One markdown file with everything a briefing fetched, to read or hand to a model. No network, no AI: it only joins
the files brief.py wrote (index.md, <sub>.md, threads/<sub>/*.md) into OUTDIR/digest.md.

  digest.py OUTDIR [--subs-file briefing_subs.txt] [--min 5] [--new 0] [--older 15] [--thread-chars 30000]

For each subreddit, in the order of the subs file:
- the new posts that got at least --min points or --min comments, at most --new of them by points when --new is set
  (all of them are in <sub>.md),
- the --older older threads that got the most new comments,
- the threads the briefing read, each with only the comments from the window under what they reply to. A thread is
  cut at --thread-chars; comments are sorted by top, so the cut drops the lowest-ranked ones and says how much.
"""

import argparse
import glob
import os
import re

OUT = "."
ENTRY = re.compile(r"^(\d+)\. (.+)\n   id (\w+) · u/(\S+) · (\S+) points · (\S+) comments · posted (\S+)(.*)\n   (\S+)", re.M)


def entries(text, heading):
    """The numbered posts under a `## heading` of a <sub>.md file."""
    part = text.split(f"## {heading}", 1)
    if len(part) < 2:
        return []
    part = part[1].split("\n## ", 1)[0]
    found = []
    for _, title, pid, _, points, comments, posted, rest, url in ENTRY.findall(part):
        flair = re.search(r"flair: ([^·]+)", rest)
        found.append(dict(title=title, id=pid, points=points, comments=comments, posted=posted, url=url,
                          flair=flair.group(1).strip() if flair else "", how=", ".join(re.findall(r"\+\d+ comments since the last briefing|\d+ in the stream", rest)),
                          file=(re.search(r"file (\S+)", rest) or [None, ""])[1]))
    return found


def number(value):
    return int(value) if re.fullmatch(r"-?\d+", value) else 0


def post_line(post):
    parts = [f"{post['points']} points", f"{post['comments']} comments", post["posted"][:16].replace("T", " ") + "Z"]
    if post["flair"]:
        parts.append(post["flair"])
    if post["how"]:
        parts.append(post["how"])
    return f"- {post['title']} ({' · '.join(parts)}) {post['url']}"


def thread_text(path, limit):
    text = open(path).read().strip()
    # The thread's own headings sit under the digest's subreddit and thread headings.
    text = re.sub(r"^## ", "##### ", text, flags=re.M)
    lines = text.split("\n", 2)
    body = lines[2] if len(lines) > 2 else ""
    if len(body) > limit:
        cut = body.rfind("\n- u/", 0, limit)
        cut = cut if cut > limit // 2 else limit
        body = body[:cut] + f"\n\n[Cut here: {len(body) - cut:,} more characters of lower-ranked comments in {os.path.relpath(path, OUT)}]"
    return f"#### {lines[0]}\n{lines[1] if len(lines) > 1 else ''}\n\n{body.strip()}"


def main():
    global OUT
    here = os.path.dirname(os.path.abspath(__file__))
    parser = argparse.ArgumentParser()
    parser.add_argument("out")
    parser.add_argument("--subs-file", default=os.path.join(here, "briefing_subs.txt"))
    parser.add_argument("--min", type=int, default=5, help="list new posts with at least this many points or comments")
    parser.add_argument("--new", type=int, default=0, help="list at most this many of those, by points (0: all)")
    parser.add_argument("--older", type=int, default=15, help="older threads with new comments to list")
    parser.add_argument("--thread-chars", type=int, default=30000)
    args = parser.parse_args()
    OUT = os.path.abspath(args.out)

    index = open(os.path.join(OUT, "index.md")).read()
    order = [line.split("#")[0].strip() for line in open(args.subs_file)]
    order = [sub for sub in order if sub]
    briefed = [os.path.basename(path)[:-3] for path in glob.glob(os.path.join(OUT, "*.md")) if os.path.basename(path) not in ("index.md", "digest.md")]
    subs = [sub for sub in order if sub in briefed] + sorted(sub for sub in briefed if sub not in order)

    doc = [index.strip().replace("# Reddit since", "# Reddit digest: since", 1), "",
           "Points and comment counts are live at the time read. Threads show only the comments from the window, each under "
           "what it replies to; earlier comments shown for context end in \"earlier, shortened\". Every new post, with no "
           f"cut-off, is in <sub>.md next to this file.", ""]
    for sub in subs:
        text = open(os.path.join(OUT, f"{sub}.md")).read()
        new = entries(text, "New posts, by points")
        older = entries(text, "Older threads with new comments, most first")
        summary = next((line for line in text.splitlines() if re.match(r"\d+ new posts\.", line)), "")
        qualified = [post for post in new if number(post["points"]) >= args.min or number(post["comments"]) >= args.min]
        shown = sorted(qualified, key=lambda post: number(post["points"]), reverse=True)[:args.new] if args.new else qualified
        heading = (f"New posts with {args.min}+ points or {args.min}+ comments: {len(shown)} of {len(new)}" if len(shown) == len(qualified)
                   else f"The {len(shown)} new posts with the most points, of {len(qualified)} with {args.min}+ points or comments ({len(new)} new in all)")
        doc += [f"## r/{sub}", "", summary, "", f"### {heading}", ""]
        doc += [post_line(post) for post in shown] or ["(none)"]
        doc += ["", f"### Older threads with the most new comments: {min(len(older), args.older)} of {len(older)}", ""]
        doc += [post_line(post) for post in older[:args.older]] or ["(none)"]
        files = sorted(glob.glob(os.path.join(OUT, "threads", sub, "*.md")))
        doc += ["", f"### The {len(files)} most active threads, with their new comments", ""]
        for path in files:
            doc += [thread_text(path, args.thread_chars), ""]
    with open(os.path.join(OUT, "digest.md"), "w") as f:
        f.write("\n".join(doc).rstrip() + "\n")
    size = os.path.getsize(os.path.join(OUT, "digest.md"))
    print(f"Wrote {os.path.join(OUT, 'digest.md')}: {len(subs)} subreddits, {size:,} bytes")


if __name__ == "__main__":
    main()
