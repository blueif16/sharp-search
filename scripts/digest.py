#!/usr/bin/env python3
"""Markdown files with everything a briefing fetched, to read or hand to a model. No network, no AI: it only joins
the files brief.py wrote (index.md, <sub>.md, threads/<sub>/*.md).

  digest.py OUTDIR [--subs-file briefing_subs.txt] [--min 5] [--new 0] [--text 300] [--older 5] [--thread-chars 3000]

Writes OUTDIR/digest.md with every subreddit, and OUTDIR/digest-<group>.md with each group's subreddits when the subs
file gives groups. The subs file's columns (subreddit, group, threads, new, min, text) set each subreddit's own
--new, --min and --text; a line with only a name takes the options. For each subreddit, in the subs file's order:
- the new posts that got at least `min` points or `min` comments, the `new` of them with the most points (0: all),
  each with its link and the first `text` characters of its own text,
- the --older older threads that got the most new comments, with half as much of their text,
- the threads the briefing read, each with only the comments from the window under what they reply to. A thread is
  cut at --thread-chars; comments are sorted by top, so the cut drops the lowest-ranked ones and says how much.
"""

import argparse
import glob
import os
import re

OUT = "."
ENTRY = re.compile(r"^(\d+)\. (.+)\n   id (\w+) · u/(\S+) · (\S+) points · (\S+) comments · posted (\S+)(.*)\n   (\S+)"
                   r"(?:\n   link: (\S+))?(?:\n   text: (.*))?", re.M)


def entries(text, heading):
    """The numbered posts under a `## heading` of a <sub>.md file."""
    part = text.split(f"## {heading}", 1)
    if len(part) < 2:
        return []
    part = part[1].split("\n## ", 1)[0]
    found = []
    for _, title, pid, _, points, comments, posted, rest, url, link, body in ENTRY.findall(part):
        flair = re.search(r"flair: ([^·]+)", rest)
        found.append(dict(title=title, id=pid, points=points, comments=comments, posted=posted, url=url, link=link,
                          body=body, flair=flair.group(1).strip() if flair else "",
                          how=", ".join(re.findall(r"\+\d+ comments since the last briefing|\d+ in the stream", rest)),
                          file=(re.search(r"file (\S+)", rest) or [None, ""])[1]))
    return found


def number(value):
    return int(value) if re.fullmatch(r"-?\d+", value) else 0


def shorten(text, limit):
    text = text.rstrip("…")
    if len(text) <= limit:
        return text
    cut = text.rfind(" ", 0, limit)
    return text[:cut if cut > limit * 0.7 else limit].rstrip(" ,.;:") + " …"


def post_line(post, text_chars):
    parts = [f"{post['points']} points", f"{post['comments']} comments", post["posted"][:16].replace("T", " ") + "Z"]
    if post["flair"]:
        parts.append(post["flair"])
    if post["how"]:
        parts.append(post["how"])
    out = f"- {post['title']} ({' · '.join(parts)}) {post['url']}"
    if post["link"]:
        out += f"\n  Link: {post['link']}"
    if post["body"] and text_chars > 0:
        out += f"\n  > {shorten(post['body'], text_chars)}"
    return out


def thread_text(path, limit):
    text = open(path).read().strip()
    # The thread's own headings sit under the digest's subreddit and thread headings.
    text = re.sub(r"^## ", "##### ", text, flags=re.M)
    # Comment ids are for fetching more, which a reader of the digest can't do.
    text = re.sub(r" · id \w+", "", text)
    lines = text.split("\n", 2)
    body = lines[2] if len(lines) > 2 else ""
    if len(body) > limit:
        cut = body.rfind("\n- u/", 0, limit)
        cut = cut if cut > limit // 2 else limit
        body = body[:cut] + f"\n\n[Cut here: {len(body) - cut:,} more characters of lower-ranked comments in {os.path.relpath(path, OUT)}]"
    return f"#### {lines[0]}\n{lines[1] if len(lines) > 1 else ''}\n\n{body.strip()}"


def settings(path, args):
    """Each subreddit's group and limits from the subs file, in its order."""
    found = {}
    for raw in open(path):
        fields = raw.split("#")[0].split()
        if not fields:
            continue
        values = fields[2:6] + [None] * (4 - len(fields[2:6]))
        _, new, least, text = (int(v) if v is not None else None for v in values)
        found[fields[0]] = dict(group=fields[1] if len(fields) > 1 else "",
                                new=args.new if new is None else new,
                                min=args.min if least is None else least,
                                text=args.text if text is None else text)
    return found


def section(sub, conf, args):
    text = open(os.path.join(OUT, f"{sub}.md")).read()
    new = entries(text, "New posts, by points")
    older = entries(text, "Older threads with new comments, most first")
    summary = next((line for line in text.splitlines() if re.match(r"\d+ new posts\.", line)), "")
    least = conf["min"]
    qualified = [post for post in new if number(post["points"]) >= least or number(post["comments"]) >= least]
    shown = sorted(qualified, key=lambda post: number(post["points"]), reverse=True)[:conf["new"]] if conf["new"] else qualified
    heading = (f"New posts with {least}+ points or {least}+ comments: {len(shown)} of {len(new)}" if len(shown) == len(qualified)
               else f"The {len(shown)} new posts with the most points, of {len(qualified)} with {least}+ points or comments ({len(new)} new in all)")
    doc = [f"## r/{sub}" + (f" ({conf['group']})" if conf["group"] else ""), "", summary, "", f"### {heading}", ""]
    doc += [post_line(post, conf["text"]) for post in shown] or ["(none)"]
    doc += ["", f"### Older threads with the most new comments: {min(len(older), args.older)} of {len(older)}", ""]
    doc += [post_line(post, conf["text"] // 2) for post in older[:args.older]] or ["(none)"]
    files = sorted(glob.glob(os.path.join(OUT, "threads", sub, "*.md")))
    doc += ["", f"### The {len(files)} most active threads, with their new comments", ""]
    for path in files:
        doc += [thread_text(path, args.thread_chars), ""]
    return doc


def main():
    global OUT
    here = os.path.dirname(os.path.abspath(__file__))
    parser = argparse.ArgumentParser()
    parser.add_argument("out")
    parser.add_argument("--subs-file", default=os.path.join(here, "briefing_subs.txt"))
    parser.add_argument("--min", type=int, default=5, help="list new posts with at least this many points or comments")
    parser.add_argument("--new", type=int, default=0, help="list at most this many of those, by points (0: all)")
    parser.add_argument("--text", type=int, default=300, help="characters of each listed post's own text")
    parser.add_argument("--older", type=int, default=5, help="older threads with new comments to list")
    parser.add_argument("--thread-chars", type=int, default=3000)
    args = parser.parse_args()
    OUT = os.path.abspath(args.out)

    index = open(os.path.join(OUT, "index.md")).read()
    conf = settings(args.subs_file, args)
    briefed = [os.path.basename(path)[:-3] for path in glob.glob(os.path.join(OUT, "*.md"))
               if os.path.basename(path) != "index.md" and not os.path.basename(path).startswith("digest")]
    subs = [sub for sub in conf if sub in briefed] + sorted(sub for sub in briefed if sub not in conf)
    default = dict(group="", new=args.new, min=args.min, text=args.text)
    head = [index.strip().replace("# Reddit since", "# Reddit digest: since", 1), "",
            "Points and comment counts are live at the time read. A listed post's `>` line is the start of its own text. "
            "Threads show only the comments from the window, each under what it replies to; earlier comments shown for "
            "context end in \"earlier, shortened\". Every new post, with no cut-off, is in <sub>.md next to this file.", ""]
    parts = {sub: section(sub, conf.get(sub, default), args) for sub in subs}
    written = []
    for name, members in [("digest", subs)] + [
            (f"digest-{group}", [sub for sub in subs if conf.get(sub, default)["group"] == group])
            for group in dict.fromkeys(conf[sub]["group"] for sub in subs if sub in conf and conf[sub]["group"])]:
        doc = list(head) if name == "digest" else [f"# Reddit digest, group {name[7:]}: " + ", ".join(f"r/{s}" for s in members), ""] + head[2:]
        for sub in members:
            doc += parts[sub]
        path = os.path.join(OUT, f"{name}.md")
        with open(path, "w") as f:
            f.write("\n".join(doc).rstrip() + "\n")
        written.append(f"{name}.md {os.path.getsize(path):,} bytes")
    print(f"Wrote {len(subs)} subreddits to {OUT}: " + ", ".join(written))


if __name__ == "__main__":
    main()
