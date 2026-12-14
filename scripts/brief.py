"""What happened in some subreddits since a time: every new post, the threads with new comments, and those threads'
new comments. Runs inside the sharp-search image (see cloud_reddit.sh), so Reddit is read from there.

  brief.py --subs ClaudeCode,codex:5 --since 24h|90m|2d|<ISO time>|last [--threads 10|all] [--track 3d]

A subreddit written as name:N has N threads read, in place of --threads.

For each subreddit:
- posts: /new/ read back to the time (all of them, live points and comment counts), and further back to --track so
  older threads' live comment counts are known too, plus the first page of hot.
- comments: the subreddit's newest-comments stream, as far back as Reddit lists it (about 1,000 comments, which is
  4-10 h in a busy subreddit).
- older threads with new comments: their live comment count against the count saved by the previous briefing
  (/state/state.json), and the stream. The first briefing has only the stream for them.
- the most active threads (new posts by comments, older threads by new comments) are read whole and written with
  only the comments since the time, under what they reply to. Pinned posts and AutoModerator's are listed but not
  read: they are the weekly megathreads, which would crowd out the posts people made.
- each post is listed with its link (for a link post) and the start of its text.
Writes /out/index.md, /out/<sub>.md and /out/threads/<sub>/<n>_<id>.md, and saves the counts to /state/state.json.
"""

import argparse
import concurrent.futures
import json
import os
import time
from collections import Counter

import fetch
import reddit

STATE = "/state/state.json"
OUT = "/out"
# Posts older than this are dropped from the saved counts.
KEEP = 8 * 86400
# How much of a post's own text each <sub>.md keeps; digest.py cuts it further.
TEXT = 2000


def load_state():
    try:
        with open(STATE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def line(post, extra=""):
    link = post.get("url_overridden_by_dest") or ("" if post.get("is_self") else post.get("url") or "")
    text = " ".join((post.get("selftext") or "").split())
    return (f"{post.get('title')}\n   id {post['id']} · u/{post.get('author')} · {post.get('score')} points · "
            f"{post.get('num_comments')} comments · posted {reddit.stamp(post.get('created_utc'))}"
            + (f" · flair: {post['link_flair_text']}" if post.get("link_flair_text") else "") + extra
            + f"\n   {reddit.WWW}{post.get('permalink')}"
            + (f"\n   link: {link}" if link and "/comments/" not in link else "")
            + (f"\n   text: {text[:TEXT]}{'…' if len(text) > TEXT else ''}" if text else ""))


def readable(post):
    """Whether to read a thread whole: not a pinned or AutoModerator megathread."""
    return not post.get("stickied") and post.get("author") != "AutoModerator"


def brief(sub, since, track, threads_wanted, saved):
    started = time.monotonic()
    deadline = started + 900
    read_at = time.time()
    where = f"/r/{sub}"
    tracked, _, _ = reddit.pages(f"{where}/new/", min(since, track), deadline)
    hot = reddit.get_json(f"{reddit.OLD}{where}/hot/.json?limit=100&raw_json=1", deadline)
    posts = {post["id"]: post for post in tracked}
    for child in hot.get("data", {}).get("children", []):
        if not child["data"].get("promoted"):
            posts.setdefault(child["data"]["id"], child["data"])
    stream, _, complete = reddit.pages(f"{where}/comments/", since, deadline)
    in_stream = Counter(item["link_id"][3:] for item in stream)
    stream_from = min((item["created_utc"] for item in stream), default=read_at)
    before = saved.get(sub, {})
    last = before.get("_read")

    new_posts = sorted((post for post in posts.values() if post.get("created_utc", 0) >= since), key=lambda post: -(post.get("score") or 0))
    older = []
    for post in posts.values():
        if post.get("created_utc", 0) >= since:
            continue
        grew = post.get("num_comments", 0) - before[post["id"]]["comments"] if post["id"] in before else None
        seen = in_stream.get(post["id"], 0)
        if (grew or 0) > 0 or seen:
            older.append((max(grew or 0, seen), grew, seen, post))
    # Threads the stream saw that aren't in /new/'s range or hot: older threads people still reply to.
    for link, seen in in_stream.items():
        if link not in posts:
            item = next(item for item in stream if item["link_id"][3:] == link)
            stub = {"id": link, "title": item.get("link_title"), "author": item.get("link_author"), "score": "?", "num_comments": "?",
                    "permalink": item.get("link_permalink", "").replace(reddit.OLD, ""), "created_utc": 0}
            older.append((seen, None, seen, stub))
    older.sort(key=lambda entry: -entry[0])

    # The threads to read: by how many comments they got in the window.
    ranked = [(post.get("num_comments") or 0, post) for post in new_posts] + [(activity, post) for activity, _, _, post in older]
    ranked = [entry for entry in sorted(ranked, key=lambda entry: -entry[0]) if entry[0] > 0 and readable(entry[1])]
    chosen = ranked if threads_wanted == "all" else ranked[:int(threads_wanted)]
    files = {}
    os.makedirs(f"{OUT}/threads/{sub}", exist_ok=True)
    for n, (_, post) in enumerate(chosen, 1):
        name = f"threads/{sub}/{n:02d}_{post['id']}.md"
        try:
            page = reddit.thread(sub, post["id"], None, {}, since)
        except fetch.Unreadable as error:
            files[post["id"]] = f"(couldn't read: {error})"
            continue
        if page:
            with open(f"{OUT}/{name}", "w") as f:
                f.write(f"{page['title']}\n{page['url']}\n\n{page['text']}\n")
            files[post["id"]] = name

    out = [f"# r/{sub} since {reddit.stamp(since)}", "",
           f"Read {reddit.stamp(read_at)} in {time.monotonic() - started:.0f} s. Points and comment counts are live.", ""]
    coverage = ("The comment stream covers the whole window." if complete else
                f"Reddit lists only the newest ~1,000 comments, so the comment stream covers {reddit.stamp(stream_from)} on, "
                f"the last {(read_at - stream_from) / 3600:.1f} h.")
    basis = (f"Older threads' new comments: their comment count now against the last briefing at {reddit.stamp(last)}, and the stream."
             if last else "First briefing here: older threads' new comments come from the stream only. From the next briefing on, "
             "comment counts are compared with this one.")
    out += [f"{len(new_posts)} new posts. {len(stream)} comments in the stream. {len(older)} older threads with new comments. "
            f"{len([f for f in files.values() if f.endswith('.md')])} threads read (files below).", "", coverage, basis, ""]
    out += ["## New posts, by points", ""]
    for n, post in enumerate(new_posts, 1):
        out.append(f"{n}. " + line(post, f" · file {files[post['id']]}" if post["id"] in files else ""))
    out += ["", "## Older threads with new comments, most first", ""]
    for n, (activity, grew, seen, post) in enumerate(older, 1):
        how = []
        if grew is not None:
            how.append(f"+{grew} comments since the last briefing")
        if seen:
            how.append(f"{seen} in the stream")
        out.append(f"{n}. " + line(post, " · " + ", ".join(how) + (f" · file {files[post['id']]}" if post["id"] in files else "")))
    with open(f"{OUT}/{sub}.md", "w") as f:
        f.write("\n".join(out) + "\n")

    counts = {post["id"]: {"comments": post.get("num_comments", 0), "score": post.get("score", 0), "posted": post.get("created_utc", 0)}
              for post in posts.values() if isinstance(post.get("num_comments"), int)}
    counts.update({key: value for key, value in before.items() if key != "_read" and key not in counts
                   and value.get("posted", 0) > read_at - KEEP})
    counts["_read"] = read_at
    summary = (f"r/{sub}: {len(new_posts)} new posts, {len(older)} older threads with new comments, "
               f"{len([f for f in files.values() if f.endswith('.md')])} threads read. Stream covers "
               f"{'the whole window' if complete else f'the last {(read_at - stream_from) / 3600:.1f} h'}.")
    return sub, counts, summary


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--subs", required=True)
    parser.add_argument("--since", default="24h")
    parser.add_argument("--threads", default="10")
    parser.add_argument("--track", default="3d")
    args = parser.parse_args()
    saved = load_state()
    wanted = {}
    for entry in args.subs.split(","):
        name, _, threads = entry.strip().partition(":")
        if name:
            wanted[name] = threads or args.threads
    subs = list(wanted)
    track = reddit.parse_since(args.track)
    started = time.time()
    results = {}
    with concurrent.futures.ThreadPoolExecutor(3) as pool:
        jobs = {}
        for sub in subs:
            if args.since == "last":
                since = saved.get(sub, {}).get("_read") or reddit.parse_since("24h")
            else:
                since = reddit.parse_since(args.since)
            jobs[pool.submit(brief, sub, since, track, wanted[sub], saved)] = sub
        for job in concurrent.futures.as_completed(jobs):
            sub = jobs[job]
            try:
                _, counts, summary = job.result()
                saved[sub] = counts
                results[sub] = summary
            except Exception as error:
                results[sub] = f"r/{sub}: failed ({error!r})"
            print(results[sub], flush=True)
    with open(f"{OUT}/index.md", "w") as f:
        f.write(f"# Reddit since {args.since}, read {reddit.stamp(started)}\n\n"
                + "\n".join(f"- {results[sub]} See {sub}.md." for sub in subs) + "\n")
    with open(STATE + ".tmp", "w") as f:
        json.dump(saved, f)
    os.replace(STATE + ".tmp", STATE)


if __name__ == "__main__":
    main()
