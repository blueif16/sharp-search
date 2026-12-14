"""Reddit threads and subreddit listings, whole and with live numbers, from old Reddit's JSON.

A Reddit page shows part of a thread. The rest sits behind "load more comments", which asks /api/morechildren for
the hidden comments, and behind "continue this thread", which opens a comment's own page. This does both for every
stub until none is left: the thread's JSON first, then the hidden comments BATCH at a time.

A /api/morechildren answer holds about 100 items. When the comments asked for don't fit, it returns new stubs for
some of what it left out, but not for all of it, and it also leaves out comments that are gone from Reddit (removed
or deleted). So a comment left out is asked for again (see load_hidden) before it is counted as gone. Measured on
r/OpenAI: asking 25 at a time this way gives the same comments as asking for each one on its own, with a tenth of
the requests.

old.reddit.com answers link previews with JSON. Safari gets a login wall there and www.reddit.com refuses JSON, so
these requests are made as a link preview, like fetch.py's fallbacks.

thread() and listing() return {"url", "title", "text"} like fetch.fetch, or None when the address isn't a Reddit
thread or listing or old Reddit refuses, so the caller can fetch it the usual way.
"""

import json
import re
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

import fetch

HOSTS = {"reddit.com", "www.reddit.com", "old.reddit.com", "new.reddit.com", "np.reddit.com", "m.reddit.com", "sh.reddit.com"}
OLD = "https://old.reddit.com"
WWW = "https://www.reddit.com"
MAX_BYTES = 32 << 20
# Seconds for one thread with all its hidden comments. A 13,000-comment thread needs a few hundred requests.
TIMEOUT = 240
# Hidden comments asked for in one request. Measured: 25 needs the fewest requests, since about 100 comments fit in a
# response and each hidden comment brings its replies.
BATCH = 25
# Items in a /api/morechildren answer from which on it may have left comments out for room. Measured on three threads
# (380 answers): comments were crowded out only of answers with 100 or more items; every comment left out of a
# smaller answer was gone from Reddit.
FULL = 90
# Between requests, so a long thread doesn't trip Reddit's rate limit. HTTP 429 is waited out in get_json.
PAUSE = 0.05
THREAD = re.compile(r"^(?:/r/([^/]+))?/comments/([a-z0-9]+)(?:/([^/]*))?(?:/([a-z0-9]+))?/?$")
# /r/<sub>/comments/ is the subreddit's newest comments.
LISTING = re.compile(r"^/r/([^/]+)(?:/(hot|new|top|rising|controversial|best|comments))?/?$")
# ?since= takes 24h, 90m, 2d, 1w, an ISO time or date (UTC unless it says otherwise) or epoch seconds.
SINCE = re.compile(r"^(\d+(?:\.\d+)?)\s*([mhdw])$")
# Old Reddit lists at most about 1,000 items in any listing, 100 a page.
PAGES = 10
# Share links from the apps, /r/<sub>/s/<code>, redirect to the thread or comment they share.
SHARE = re.compile(r"^/r/[^/]+/s/[A-Za-z0-9]+/?$")
# A user's posts and comments together (overview), or only one of them.
USER = re.compile(r"^/(?:u|user)/([A-Za-z0-9_-]+)(?:/(overview|submitted|comments))?/?$")
# Posts that link to a site.
DOMAIN = re.compile(r"^/domain/([A-Za-z0-9.-]+)(?:/(hot|new|top|rising|controversial))?/?$")
ABOUT = re.compile(r"^/r/([^/+]+)/about/?$")
# Subreddits whose name or description matches ?q=.
FIND = re.compile(r"^/subreddits/search/?$")
# Posts by ID, comma-separated, with or without t3_.
BY_ID = re.compile(r"^/by_id/((?:(?:t3_)?[a-z0-9]+,?)+)/?$")


def fetch_reddit(address, shared=False):
    """The page for a Reddit thread or listing, or None to fetch `address` the usual way."""
    try:
        parts = urlsplit(address)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    path = re.sub(r"/{2,}", "/", parts.path)
    query = dict(parse_qsl(parts.query))
    if parts.scheme not in ("http", "https"):
        return None
    if host != "redd.it" and host not in HOSTS:
        return None
    since = None
    if "since" in query:
        try:
            since = parse_since(query.pop("since"))
        except ValueError as error:
            return {"url": address, "title": "Reddit", "text": str(error)}
    try:
        if host == "redd.it" and (found := re.match(r"^/([a-z0-9]+)/?$", path)):
            return thread(None, found.group(1), None, query, since)
        if host not in HOSTS:
            return None
        if SHARE.match(path) and not shared:
            return fetch_reddit(share_target(address), shared=True)
        if found := THREAD.match(path):
            # New Reddit links a comment as /comments/<post>/comment/<comment>/, old Reddit as /comments/<post>/<slug>/<comment>/.
            subreddit, post, _, comment = found.groups()
            return thread(subreddit, post, comment, query, since)
        if found := ABOUT.match(path):
            return about(found.group(1))
        if found := LISTING.match(path):
            return listing(found.group(1), found.group(2) or ("new" if since else "hot"), query, since)
        if found := DOMAIN.match(path):
            return listing(found.group(1), found.group(2) or ("new" if since else "hot"), query, since, kind="domain")
        if found := USER.match(path):
            return user(found.group(1), found.group(2) or "overview", query, since)
        if FIND.match(path):
            return find_subreddits(query)
        if found := BY_ID.match(path):
            return by_id(found.group(1))
    except fetch.Unreadable as error:
        print(f"reddit.py: old Reddit failed for {address} ({error}), fetching it the usual way", file=sys.stderr)
        return None
    return None


def session():
    return fetch.requests.Session(headers={"user-agent": fetch.AGENTS[1]})


def share_target(address):
    """Where a share link redirects to. Only its first bytes are read."""
    with session() as s:
        final, _, _, _ = fetch.load(s, time.monotonic() + 20, "GET", address, limit=1 << 16)
    return final


def get_json(address, deadline):
    """Old Reddit's JSON at `address`. Waits and tries again twice when Reddit says to slow down."""
    for attempt in range(3):
        try:
            with session() as s:
                _, kind, charset, body = fetch.load(s, deadline, "GET", address, limit=MAX_BYTES)
        except fetch.Unreadable as error:
            if "429" in str(error) and attempt < 2:
                time.sleep(5 * (attempt + 1))
                continue
            raise
        if "json" not in kind:
            raise fetch.Unreadable(f"old Reddit answered with {kind}")
        try:
            return json.loads(body.decode(charset or "utf-8", errors="replace"))
        except ValueError:
            raise fetch.Unreadable(f"old Reddit's answer wasn't whole JSON ({len(body)} bytes)")
    raise fetch.Unreadable("HTTP 429")


def stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if seconds else "?"


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_since(value):
    """Epoch seconds from 24h, 90m, 2d, 1w, an ISO time or date, or epoch seconds."""
    value = value.strip()
    if found := SINCE.match(value):
        return time.time() - float(found.group(1)) * {"m": 60, "h": 3600, "d": 86400, "w": 604800}[found.group(2)]
    if re.fullmatch(r"\d{9,11}", value):
        return float(value)
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"since={value} isn't a time. Use 24h, 90m, 2d, 1w, an ISO time such as 2026-12-13T08:00:00Z, or epoch seconds.")
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).timestamp()


def pages(path, cutoff, deadline, most=PAGES, after=None, query=None):
    """The items of an old Reddit listing (newest first, as /new/ and /comments/ are) made since `cutoff`, read 100 a
    page until one is older or the listing ends. Returns the items, the next page's `after`, and whether the items
    reach back to `cutoff`: a listing that ends near 1,000 items was cut off by Reddit, not by time."""
    items, listed = [], 0
    for _ in range(most):
        page = get_json(f"{OLD}{path}.json?" + urlencode({**(query or {}), "limit": 100, "raw_json": 1, **({"after": after} if after else {})}), deadline)
        children = [child["data"] for child in page.get("data", {}).get("children", []) if not child["data"].get("promoted")]
        listed += len(children)
        items += [item for item in children if item.get("created_utc", 0) >= cutoff]
        after = page.get("data", {}).get("after")
        # Pinned posts can sit above newer ones.
        if any(item.get("created_utc", 0) < cutoff and not item.get("stickied") for item in children):
            return items, after, True
        if not after:
            return items, None, listed < 900
        time.sleep(PAUSE)
    return items, after, False


# MARK: Threads


class Comments:
    """A thread's comments by ID, each parent's replies in the order they arrived, and the stubs not yet followed."""

    def __init__(self):
        self.by_id = {}
        self.replies = defaultdict(list)
        self.hidden = []
        self.continued = []

    def add(self, things):
        """Add comments in either shape Reddit sends: nested in a thread's JSON, or flat from /api/morechildren."""
        for thing in things:
            data = thing.get("data") or {}
            if thing.get("kind") == "t1":
                replies = data.pop("replies", None)
                if data["id"] not in self.by_id:
                    self.by_id[data["id"]] = data
                    self.replies[data["parent_id"]].append(data["id"])
                if isinstance(replies, dict):
                    self.add(replies["data"]["children"])
            elif thing.get("kind") == "more":
                if data.get("children"):
                    self.hidden += [comment for comment in data["children"] if comment not in self.by_id]
                else:
                    # "continue this thread": the parent's own page has its replies.
                    self.continued.append(data["parent_id"].split("_", 1)[-1])


def load_hidden(comments, base, post, sort, deadline):
    """Follow every stub until none is left or time runs out. Returns IDs gone from Reddit and IDs not read, by reason.

    A hidden comment that an answer leaves out is asked for again with the others left out, BATCH at a time. Missing
    from that answer too, and the answer wasn't full, it is gone. Left out of a full answer, it is asked for on its
    own, and missing then, it is gone."""
    gone, unread, settled, opened = set(), defaultdict(list), set(), set()
    again, alone, stubbed = [], [], defaultdict(int)
    while True:
        later = set(again) | set(alone)
        waiting = [c for c in dict.fromkeys(comments.hidden) if c not in comments.by_id and c not in settled and c not in later]
        comments.hidden = []
        continued = [parent for parent in dict.fromkeys(comments.continued) if parent not in opened]
        comments.continued = []
        if not (waiting or again or alone or continued):
            break
        if time.monotonic() > deadline - 10:
            unread[f"time limit of {TIMEOUT} s reached"] += waiting + again + alone
            unread[f"time limit of {TIMEOUT} s reached, replies of these comments"] += continued
            break
        batches = [(waiting[at:at + BATCH], "first") for at in range(0, len(waiting), BATCH)] + \
                  [(again[at:at + BATCH], "again") for at in range(0, len(again), BATCH)] + [([comment], "alone") for comment in alone]
        again, alone = [], []
        for batch, turn in batches:
            address = f"{OLD}/api/morechildren.json?" + urlencode(
                {"api_type": "json", "link_id": f"t3_{post}", "sort": sort, "raw_json": 1, "children": ",".join(batch)}, safe=",")
            try:
                answer = get_json(address, deadline)
            except fetch.Unreadable as error:
                unread[str(error)] += batch
                settled.update(batch)
                continue
            things = answer.get("json", {}).get("data", {}).get("things", [])
            comments.add(things)
            back = set(comments.hidden)
            for comment in batch:
                if comment in comments.by_id:
                    continue
                if comment in back:
                    # It came back as another stub. Three times is enough.
                    stubbed[comment] += 1
                    if stubbed[comment] >= 3:
                        unread["Reddit answered only with a stub"].append(comment)
                        settled.add(comment)
                    continue
                if turn == "first":
                    again.append(comment)
                elif turn == "again" and len(things) >= FULL:
                    alone.append(comment)
                else:
                    gone.add(comment)
                    settled.add(comment)
            time.sleep(PAUSE)
        for parent in continued:
            opened.add(parent)
            try:
                page = get_json(f"{OLD}{base}{parent}/.json?" + urlencode({"limit": 500, "sort": sort, "raw_json": 1}), deadline)
            except fetch.Unreadable as error:
                unread[f"{error}, replies of these comments"].append(parent)
                continue
            comments.add(page[1]["data"]["children"])
            time.sleep(PAUSE)
    return gone - set(comments.by_id), {reason: ids for reason, ids in unread.items() if ids}


def render(comments, ids, depth, lines, keep=None, cutoff=0):
    """Comments as nested lines. With `keep`, only those IDs, and the ones from before `cutoff` (there as what newer
    comments reply to) are marked and shortened."""
    pad = "  " * depth
    for comment in ids:
        if keep is not None and comment not in keep:
            continue
        data = comments.by_id[comment]
        earlier = data.get("created_utc", 0) < cutoff
        score = "score hidden" if data.get("score_hidden") else f"{data.get('score')} points"
        flags = "".join([" · OP" if data.get("is_submitter") else "", " · pinned" if data.get("stickied") else "",
                         f" · {data['distinguished']}" if data.get("distinguished") else "", " · edited" if data.get("edited") else "",
                         " · earlier, shortened" if earlier else ""])
        lines.append(f"{pad}- u/{data.get('author')} · {score} · {stamp(data.get('created_utc'))} · id {comment}{flags}")
        body = data.get("body") or ""
        if earlier and len(body) > 300:
            body = body[:300].rstrip() + " …"
        for line in body.split("\n"):
            lines.append(f"{pad}  {line}" if line.strip() else "")
        render(comments, comments.replies.get(f"t1_{comment}", []), depth + 1, lines, keep, cutoff)


def recent(comments, cutoff):
    """IDs of the comments made since `cutoff` and of the earlier comments they reply to."""
    keep = set()
    for comment, data in comments.by_id.items():
        if data.get("created_utc", 0) < cutoff:
            continue
        while comment in comments.by_id and comment not in keep:
            keep.add(comment)
            parent = comments.by_id[comment]["parent_id"]
            comment = parent[3:] if parent.startswith("t1_") else None
    return keep


def thread(subreddit, post, comment, query, since=None):
    deadline = time.monotonic() + TIMEOUT
    sort = query.get("sort", "top")
    # Old Reddit takes any slug.
    base = (f"/r/{subreddit}" if subreddit else "") + f"/comments/{post}/_/"
    page = get_json(f"{OLD}{base}{comment + '/' if comment else ''}.json?" + urlencode({"limit": 500, "sort": sort, "raw_json": 1}), deadline)
    if not (isinstance(page, list) and len(page) == 2 and page[0]["data"]["children"]):
        return None
    link = page[0]["data"]["children"][0]["data"]
    comments = Comments()
    comments.add(page[1]["data"]["children"])
    gone, unread = load_hidden(comments, f"/r/{link['subreddit']}/comments/{post}/_/", post, sort, deadline)
    permalink = link.get("permalink") or base

    # server.py puts the title and URL above the text.
    head = [" · ".join(filter(None, [
        f"r/{link.get('subreddit')}", f"u/{link.get('author')}", f"{link.get('score')} points",
        f"{link.get('num_comments')} comments (Reddit's count)", f"posted {stamp(link.get('created_utc'))}",
        f"flair: {link['link_flair_text']}" if link.get("link_flair_text") else "", "NSFW" if link.get("over_18") else "",
        "locked" if link.get("locked") else "", "archived" if link.get("archived") else ""]))]
    if not link.get("is_self") and link.get("url"):
        head.append(f"Link: {link['url']}")
    if link.get("selftext"):
        head += ["", link["selftext"]]
    left = sum(len(ids) for ids in unread.values())
    note = "".join([f", {len(gone)} more gone from Reddit (removed or deleted, listed at the end)" if gone else "",
                    f", {left} not loaded (listed at the end)" if left else ""])
    if since is None:
        keep, summary = None, f"## Comments: {len(comments.by_id)} shown, sorted by {sort}{note}"
    else:
        keep = recent(comments, since)
        new = sum(comments.by_id[c].get("created_utc", 0) >= since for c in keep)
        summary = (f"## Comments: {new} since {stamp(since)}, of {len(comments.by_id)} in the thread, each under the earlier comments it "
                   f"replies to, sorted by {sort}{note}")
    lines = head + ["", summary, f"Read {now()}. Scores and counts are live.", ""]
    if comment:
        lines.insert(len(head), f"\nShowing the thread under comment {comment}.")
    roots = [comment] if comment and comment in comments.by_id else comments.replies.get(f"t3_{post}", [])
    render(comments, roots, 0, lines, keep, since or 0)
    for reason, ids in unread.items():
        lines += ["", f"Not loaded ({reason}): {', '.join(ids)}"]
    if gone:
        lines += ["", f"Gone from Reddit (an archive such as Arctic Shift may still have them): {', '.join(sorted(gone))}"]
    return {"url": f"{WWW}{permalink}", "title": f"{link.get('title')} : r/{link.get('subreddit')}", "text": "\n".join(lines).strip()}


# MARK: Listings


def post_lines(n, post, many):
    lines = [f"{n}. {post.get('title')}", "   " + " · ".join(filter(None, [
        f"id {post.get('id')}", f"r/{post.get('subreddit')}" if many else "", f"u/{post.get('author')}",
        f"{post.get('score')} points", f"{post.get('num_comments')} comments", stamp(post.get("created_utc")),
        f"flair: {post['link_flair_text']}" if post.get("link_flair_text") else "", "pinned" if post.get("stickied") else "",
        "NSFW" if post.get("over_18") else ""])), f"   {WWW}{post.get('permalink')}"]
    if not post.get("is_self") and post.get("url"):
        lines.append(f"   Link: {post['url']}")
    return lines


def reach(items, complete, cutoff, what):
    if complete:
        return ""
    oldest = min((item.get("created_utc", 0) for item in items), default=0)
    return (f" Reddit lists only the newest ~1,000 {what}, and these reach back to {stamp(oldest)}, "
            f"{(time.time() - oldest) / 3600:.1f} h, not to {stamp(cutoff)}.")


def listing(subreddit, sort, query, since=None, kind="r"):
    """A subreddit's posts, or with kind="domain" the posts that link to a site. `subreddit` is then the site."""
    deadline = time.monotonic() + 120
    many = kind == "domain" or "+" in subreddit or subreddit.lower() in ("all", "popular")
    where = f"/{kind}/{quote(subreddit, safe='+')}"
    label = f"{kind}/{subreddit}" if kind == "r" else f"links to {subreddit}"
    if sort == "comments":
        return comment_stream(subreddit, where, query, since, deadline, many)
    if since is not None:
        # Posts since a time come from /new/, read back to it, then put in the order asked for.
        posts, _, complete = pages(f"{where}/new/", since, deadline)
        posts = [post for post in posts if not post.get("stickied") or post.get("created_utc", 0) >= since]
        order = "by points" if sort == "top" else "newest first"
        if sort == "top":
            posts.sort(key=lambda post: -(post.get("score") or 0))
        lines = [f"## {len(posts)} posts since {stamp(since)}, {order}.{reach(posts, complete, since, 'posts')}",
                 f"Read {now()}. Scores and comment counts are live.", ""]
        for n, post in enumerate(posts, 1):
            lines += post_lines(n, post, many)
        return {"url": f"{WWW}{where}/new/", "title": f"{label} · posts since {stamp(since)}", "text": "\n".join(lines)}
    query = {**query, "limit": query.get("limit", "100"), "raw_json": 1}
    page = get_json(f"{OLD}{where}/{sort}/.json?{urlencode(query)}", deadline)
    posts = [child["data"] for child in page.get("data", {}).get("children", []) if child.get("kind") == "t3" and not child["data"].get("promoted")]
    if not posts:
        return None
    lines = [f"Read {now()}. Scores and comment counts are live. Reddit lists at most about 1,000 posts in any sort.", ""]
    for n, post in enumerate(posts, 1 + int(query.get("count", 0))):
        lines += post_lines(n, post, many)
    after = page["data"].get("after")
    if after:
        following = {k: v for k, v in query.items() if k not in ("raw_json", "after", "before")}
        following.update(after=after, count=int(query.get("count", 0)) + len(posts))
        lines += ["", f"Next page: {WWW}{where}/{sort}/?{urlencode(following)}"]
    else:
        lines += ["", "No more pages."]
    return {"url": f"{WWW}{where}/{sort}/", "title": f"{label} · {sort}", "text": "\n".join(lines)}


def comment_stream(subreddit, where, query, since, deadline, many):
    """The subreddit's newest comments, grouped by thread: the threads with the most of them first, each thread's
    comments oldest first. Without `since`, one page of 100."""
    found, after, complete = pages(f"{where}/comments/", since or 0, deadline, most=PAGES if since is not None else 1, after=query.get("after"))
    threads = defaultdict(list)
    for item in found:
        threads[item.get("link_id")].append(item)
    if since is not None:
        lines = [f"## {len(found)} comments since {stamp(since)}, in {len(threads)} threads.{reach(found, complete, since, 'comments')}"]
    else:
        lines = [f"## The newest {len(found)} comments, in {len(threads)} threads."]
    lines += [f"Read {now()}. Scores are live. Threads with the most of these comments come first; each thread's comments are "
              "oldest first, and say which comment they reply to.", ""]
    for items in sorted(threads.values(), key=lambda items: -len(items)):
        first = items[0]
        link = first.get("link_permalink") or WWW + "/".join(first.get("permalink", "").split("/")[:-2]) + "/"
        lines += [f"### {first.get('link_title')}" + (f" (r/{first.get('subreddit')})" if many else ""),
                  f"{link.replace(OLD, WWW)} · {len(items)} of these comments · thread by u/{first.get('link_author')}", ""]
        for item in sorted(items, key=lambda item: item.get("created_utc", 0)):
            parent = item.get("parent_id", "")
            to = "on the post" if parent.startswith("t3_") else f"reply to {parent[3:]}"
            score = "score hidden" if item.get("score_hidden") else f"{item.get('score')} points"
            lines.append(f"- u/{item.get('author')} · {score} · {stamp(item.get('created_utc'))} · id {item.get('id')} · {to}")
            lines += [f"  {line}" if line.strip() else "" for line in (item.get("body") or "").split("\n")]
        lines.append("")
    if since is None and after:
        lines.append(f"Next page: {WWW}/r/{subreddit}/comments/?after={after}")
    return {"url": f"{WWW}/r/{subreddit}/comments/", "title": f"r/{subreddit} · newest comments", "text": "\n".join(lines).strip()}


# MARK: Users, subreddits and posts by ID


def comment_lines(n, item):
    """A comment listed on its own, as on a user's page: where it is, then its text."""
    parent = item.get("parent_id", "")
    to = "on the post" if parent.startswith("t3_") else f"reply to {parent[3:]}"
    score = "score hidden" if item.get("score_hidden") else f"{item.get('score')} points"
    lines = [f"{n}. Comment on \"{item.get('link_title')}\" in r/{item.get('subreddit')}",
             "   " + " · ".join([f"id {item.get('id')}", f"u/{item.get('author')}", score, stamp(item.get("created_utc")), to]),
             f"   {WWW}{item.get('permalink')}"]
    lines += [f"   {line}" if line.strip() else "" for line in (item.get("body") or "").split("\n")]
    return lines


def item_lines(n, item):
    return comment_lines(n, item) if "body" in item and "link_id" in item else post_lines(n, item, True)


def user(name, where, query, since=None):
    """A user's posts and comments, newest first unless ?sort= says otherwise. With `since`, every one since then."""
    deadline = time.monotonic() + 120
    path = f"/user/{name}/{where}"
    what = {"overview": "posts and comments", "submitted": "posts", "comments": "comments"}[where]
    if since is not None:
        items, _, complete = pages(path, since, deadline, query={"sort": "new"})
        lines = [f"## {len(items)} {what} by u/{name} since {stamp(since)}, newest first.{reach(items, complete, since, what)}"]
        after = None
    else:
        query = {**query, "limit": query.get("limit", "100"), "raw_json": 1}
        page = get_json(f"{OLD}{path}/.json?{urlencode(query)}", deadline)
        items = [child["data"] for child in page.get("data", {}).get("children", []) if child.get("kind") in ("t1", "t3")]
        if not items:
            return None
        after = page.get("data", {}).get("after")
        lines = [f"## {len(items)} {what} by u/{name}, sorted by {query.get('sort', 'new')}."]
    lines += [f"Read {now()}. Scores are live. Reddit lists at most about 1,000 items for a user.", ""]
    for n, item in enumerate(items, 1 + int(query.get("count", 0)) if since is None else 1):
        lines += item_lines(n, item) + [""]
    if after:
        following = {k: v for k, v in query.items() if k not in ("raw_json", "after", "before")}
        following.update(after=after, count=int(query.get("count", 0)) + len(items))
        lines.append(f"Next page: {WWW}{path}/?{urlencode(following)}")
    return {"url": f"{WWW}{path}/", "title": f"u/{name} · {what}", "text": "\n".join(lines).strip()}


def subreddit_lines(n, sub):
    lines = [f"{n}. r/{sub.get('display_name')}: {sub.get('title') or ''}".rstrip(": "),
             "   " + " · ".join(filter(None, [f"{sub.get('subscribers')} members", f"created {stamp(sub.get('created_utc'))}",
                                              "NSFW" if sub.get("over18") else "", sub.get("subreddit_type") if sub.get("subreddit_type") != "public" else ""])),
             f"   {WWW}{sub.get('url')}"]
    if sub.get("public_description"):
        lines += [f"   {line}" for line in sub["public_description"].strip().split("\n") if line.strip()]
    return lines


def find_subreddits(query):
    """Subreddits that match ?q=, as Reddit ranks them."""
    if not query.get("q"):
        return {"url": f"{WWW}/subreddits/search/", "title": "Reddit", "text": "Add ?q= with what to look for, such as /subreddits/search?q=claude."}
    query = {**query, "limit": query.get("limit", "50"), "raw_json": 1}
    page = get_json(f"{OLD}/subreddits/search.json?{urlencode(query)}", time.monotonic() + 60)
    subs = [child["data"] for child in page.get("data", {}).get("children", []) if child.get("kind") == "t5"]
    lines = [f"## {len(subs)} subreddits for \"{query['q']}\"", f"Read {now()}.", ""]
    for n, sub in enumerate(subs, 1 + int(query.get("count", 0))):
        lines += subreddit_lines(n, sub) + [""]
    if after := page.get("data", {}).get("after"):
        following = {k: v for k, v in query.items() if k not in ("raw_json", "after", "before")}
        following.update(after=after, count=int(query.get("count", 0)) + len(subs))
        lines.append(f"Next page: {WWW}/subreddits/search?{urlencode(following)}")
    return {"url": f"{WWW}/subreddits/search?{urlencode({'q': query['q']})}", "title": f"Subreddits for {query['q']}", "text": "\n".join(lines).strip()}


def about(subreddit):
    """A subreddit's description, rules text from its sidebar, and numbers."""
    page = get_json(f"{OLD}/r/{quote(subreddit)}/about.json?raw_json=1", time.monotonic() + 60)
    sub = page.get("data") or {}
    if page.get("kind") != "t5" or not sub.get("display_name"):
        return None
    lines = subreddit_lines(1, sub)[1:2]
    if sub.get("active_user_count"):
        lines.append(f"   {sub['active_user_count']} online now")
    lines = [line.strip() for line in lines]
    if sub.get("public_description"):
        lines += ["", sub["public_description"].strip()]
    if sub.get("description"):
        lines += ["", "## Sidebar", "", sub["description"].strip()]
    lines += ["", f"Read {now()}."]
    return {"url": f"{WWW}/r/{sub['display_name']}/", "title": f"r/{sub['display_name']}: {sub.get('title') or ''}".rstrip(": "), "text": "\n".join(lines)}


def by_id(ids):
    """Posts by ID, in the order asked for, each with its live numbers."""
    names = ",".join(f"t3_{post.removeprefix('t3_')}" for post in ids.strip(",").split(","))
    page = get_json(f"{OLD}/by_id/{names}.json?raw_json=1", time.monotonic() + 60)
    posts = [child["data"] for child in page.get("data", {}).get("children", []) if child.get("kind") == "t3"]
    if not posts:
        return None
    lines = [f"## {len(posts)} posts", f"Read {now()}. Scores and comment counts are live.", ""]
    for n, post in enumerate(posts, 1):
        lines += post_lines(n, post, True)
    return {"url": f"{WWW}/by_id/{names}/", "title": f"{len(posts)} Reddit posts", "text": "\n".join(lines)}
