"""Offline tests, run inside the image with networking disabled (make test)."""

import http.server
import io
import json
import re
import resource
import socket
import threading
import time
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import fetch
import reddit
import server


def call(name, arguments):
    return server.answer({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}})["result"]


def text(result):
    return result["content"][0]["text"]


class Protocol(unittest.TestCase):
    def test_messages(self):
        initialized = server.answer({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}})
        self.assertEqual(initialized["result"]["protocolVersion"], "2025-11-25")
        self.assertIsNone(server.answer({"jsonrpc": "2.0", "method": "notifications/initialized"}), "notifications get no response")
        self.assertEqual(server.answer({"jsonrpc": "2.0", "id": "a", "method": "server/discover"})["error"]["code"], -32601)
        self.assertEqual(server.answer({"jsonrpc": "2.0", "id": 0, "method": "ping"}), {"jsonrpc": "2.0", "id": 0, "result": {}})
        self.assertEqual(server.answer_line(b"{")["error"]["code"], -32700)
        self.assertEqual(server.answer_line(b"[]")["error"]["code"], -32600)

    def test_tools(self):
        tools = server.answer({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
        self.assertEqual([tool["name"] for tool in tools], ["search", "fetch"])
        self.assertEqual(tools[0]["inputSchema"]["required"], ["query"])
        self.assertEqual(tools[1]["inputSchema"]["properties"]["offset"]["type"], "number")
        self.assertEqual(text(call("delete", {})), "Unknown tool: delete")
        self.assertTrue(call("delete", {})["isError"])


class Search(unittest.TestCase):
    def search(self, answer, **arguments):
        asked = []

        def searxng(query):
            asked.append(query)
            return answer if isinstance(answer, bytes) else json.dumps(answer).encode()

        with mock.patch.object(server, "searxng", searxng):
            return call("search", arguments), asked

    def test_results(self):
        answer = {
            "answers": ["42", {"answer": "forty-two", "url": "https://a.example"}],
            "infoboxes": [{"infobox": "Rust", "content": "A  language\nfor systems."}],
            "results": [{"title": " First ", "url": "https://one.example", "content": "One\n  two"}, {"title": "No address"},
                        {"url": "https://three.example"}, {"title": "Fourth", "url": "https://four.example"}],
            "unresponsive_engines": [["duckduckgo", "CAPTCHA"]],
        }
        result, asked = self.search(answer, query=" rust ", limit=2)
        self.assertEqual(asked, ["rust"])
        self.assertEqual(text(result), "42\n\nforty-two\n\nRust: A language for systems.\n\n"
                                       "1. First\n   https://one.example\n   One two\n\n2. https://three.example\n   https://three.example")
        result, _ = self.search(answer, query="rust", limit=0)
        self.assertIn("1. First", text(result))
        self.assertNotIn("2. ", text(result))

    def test_snippets_are_truncated(self):
        result, _ = self.search({"results": [{"url": "https://x.example", "content": "a" * 900}]}, query="x")
        self.assertEqual(text(result), "1. https://x.example\n   https://x.example\n   " + "a" * 500 + "…")

    def test_nothing_found(self):
        result, _ = self.search({"results": [], "unresponsive_engines": [["duckduckgo", "CAPTCHA"], ["google", "timeout"]]}, query="x")
        self.assertEqual(text(result), "No results found. Engines that failed: duckduckgo: CAPTCHA; google: timeout")
        result, _ = self.search({"results": []}, query="x")
        self.assertEqual(text(result), "No results found")

    def test_errors(self):
        result, asked = self.search({"results": []}, query="  ")
        self.assertEqual((text(result), result["isError"], asked), ("The query is empty", True, []))
        result, _ = self.search(b"<html>403</html>", query="x")
        self.assertEqual((text(result), result["isError"]), ("the search engine returned an invalid response", True))

    def test_query_encoding(self):
        asked = []

        def urlopen(address, timeout):
            asked.append(address)
            return io.BytesIO(b"{}")

        with mock.patch.object(server, "start_engine"), mock.patch.object(server.searxng_opener, "open", urlopen):
            server.searxng("c++ & rust?")
        self.assertEqual(asked, ["http://127.0.0.1:8888/search?q=c%2B%2B+%26+rust%3F&format=json"])

    def test_redirects_are_not_followed(self):
        # Site stands in for SearXNG, which answers "!!" queries with a redirect.
        site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=site.serve_forever, daemon=True).start()
        self.addCleanup(site.server_close)
        self.addCleanup(site.shutdown)
        with mock.patch.object(server, "start_engine"), mock.patch.object(server, "SEARXNG_PORT", site.server_port):
            result = call("search", {"query": "!! rust"})
        self.assertEqual((text(result), result["isError"]), ('"!!" shortcuts are not supported. Remove "!!" from the query', True))


class Chunks(unittest.TestCase):
    def test_chunks(self):
        loads = []

        def load(address):
            loads.append(address)
            if address != "https://one.example/":
                raise fetch.Unreadable("could not load the page")
            return {"url": address, "title": "One", "text": "a" * 40010}

        server.pages.clear()
        with mock.patch.object(fetch, "fetch", load):
            first = text(call("fetch", {"url": " https://one.example/ "}))
            rest = text(call("fetch", {"url": "https://one.example/", "offset": 40000}))
            past = text(call("fetch", {"url": "https://one.example/", "offset": 50000}))
            again = text(call("fetch", {"url": "https://one.example/"}))
            refused = call("fetch", {"url": "https://other.example/", "offset": 10})
        self.assertTrue(first.startswith("# One\nhttps://one.example/\n\naaa"), first[:40])
        self.assertTrue(first.endswith("[Characters 0-40000 of 40010. Use offset=40000 to continue]"), first[-80:])
        self.assertEqual((rest, past, again), ("a" * 10, "(offset is past the end of the page)", first))
        self.assertEqual((text(refused), refused["isError"]), ("could not load the page", True))
        self.assertEqual(loads, ["https://one.example/", "https://one.example/", "https://other.example/"], "later chunks come from the cache")


class Markdown(unittest.TestCase):
    def test_content_after_html_and_in_templates_with_undeclared_utf8(self):
        body = "<html><body><main><p>Post</p></main></body></html><template><p>A reply, sent after the page ✓</p></template>".encode()
        response = type("Response", (), {"charset_encoding": None})
        self.assertIn("A reply, sent after the page ✓", fetch.page_text(body, "https://site.test/", fetch.charset_of(response, body))[1])

    def test_templates_with_only_text_are_dropped(self):
        body = b'<html><body><p>Docs</p><template id="config">{"theme": "dark", "name": "Docs"}</template></body></html>'
        self.assertEqual(fetch.page_text(body, "https://site.test/", "utf-8")[1], "Docs")

    def test_react_streamed_content(self):
        body = b'<html><body><main><h1>Post</h1><!--$?--><template id="B:0"></template><p>Loading</p><!--/$--></main><div hidden id="S:0"><p>A reply</p></div><script>$RC("B:0","S:0")</script></body></html>'
        self.assertEqual(fetch.page_text(body, "https://site.test/", "utf-8")[1].replace("\n\n", " / "), "# Post / A reply")

    def test_links(self):
        body = b'<html><body><p><a href="#details">Details</a> of this page, <a href="/other#top">another page</a> and <a href="/ad?t=' + b"x" * 600 + b'">an ad</a></p></body></html>'
        self.assertEqual(fetch.page_text(body, "https://site.test/page", "utf-8")[1], "Details of this page, [another page](https://site.test/other#top) and an ad")

    def test_elements(self):
        body = b"<html><title>T</title><nav>Menu</nav><h2>Steps</h2><ul><li>One</li><li>Two</li></ul><table><tr><td>a</td><td>b</td></tr></table><pre>x  = 1\n  y</pre><footer>Legal</footer></html>"
        self.assertEqual(fetch.page_text(body, "https://site.test/", "utf-8"), ("T", "## Steps\n\n- One\n- Two\n\n| a | b\n\n```\nx  = 1\n  y\n```"))

    def test_table_row_is_one_line(self):
        body = b'<html><body><table><tr><th><p>Name</p></th><th>Size<br>(MB)</th></tr><tr><td></td><td> </td></tr><tr><td><ul><li>a</li><li>b</li></ul></td><td><a href="/x">1</a></td></tr></table></body></html>'
        self.assertEqual(fetch.page_text(body, "https://site.test/", "utf-8")[1], "| Name | Size (MB)\n| - a - b | [1](https://site.test/x)")

    def test_table_that_lays_out_a_page_is_blocks(self):
        text = b"word " * 300
        body = b"<html><body><table><tr><td>Menu</td><td><table><tr><td>a</td><td>b</td></tr></table></td></tr><tr><td>1<br>2</td><td><pre>x  = 1\n  y</pre></td></tr><tr><td><p>" + text + b"</p><p>End</p></td></tr></table></body></html>"
        self.assertEqual(fetch.page_text(body, "https://site.test/", "utf-8")[1], "Menu\n\n| a | b\n\n1\n2\n\n```\nx  = 1\n  y\n```\n\n" + text.decode().strip() + "\n\nEnd")

    def test_form_content_is_kept(self):
        # Some sites wrap the whole page in a form.
        body = b'<html><body>Shop<form><h1>Board</h1><label>Price <b>10</b></label><input value="1"><select><option>IT</option></select><textarea>Note</textarea><button>Buy</button></form></body></html>'
        self.assertEqual(fetch.page_text(body, "https://site.test/", "utf-8")[1], "Shop\n\n# Board\n\nPrice 10")



def comment(name, parent, author, score, body, **more):
    return {"kind": "t1", "data": {"id": name, "name": f"t1_{name}", "parent_id": parent, "author": author, "score": score,
                                    "created_utc": 1796896800, "body": body, **more}}


def nested(node, *replies):
    node["data"]["replies"] = {"kind": "Listing", "data": {"children": list(replies)}}
    return node


def more(*children, parent="t3_p1"):
    """A "load more comments" stub, or with no children a "continue this thread" stub under `parent`."""
    return {"kind": "more", "data": {"id": children[0] if children else "_", "parent_id": parent, "count": len(children), "children": list(children)}}


LINK = {"kind": "Listing", "data": {"children": [{"kind": "t3", "data": {
    "id": "p1", "title": "A post", "subreddit": "sub", "author": "op", "score": 42, "num_comments": 6, "created_utc": 1796890527,
    "permalink": "/r/sub/comments/p1/a_post/", "is_self": True, "selftext": "Post body"}}]}}
# Every comment Reddit has for the thread, by ID, flat as /api/morechildren gives them.
EVERY = {c["data"]["id"]: c for c in [
    comment("a", "t3_p1", "ann", 10, "First", is_submitter=True), comment("b", "t1_a", "bob", 3, "Hidden reply"),
    comment("c", "t3_p1", "cat", 0, "Second", score_hidden=True), comment("d", "t1_c", "dan", -2, "Deep reply"),
    comment("x", "t3_p1", "[deleted]", 1, "[deleted]")]}


class Reddit(unittest.TestCase):
    """A fake old Reddit: the thread page shows a, c and x. a's reply b is behind "load more comments", c's reply d
    behind "continue this thread". /api/morechildren answers with at most `full` comments and drops the rest."""

    def reddit(self, top=None, every=None, failing=(), full=10, stub_for=()):
        every = {**EVERY, **(every or {})}
        top = top or [nested(dict(EVERY["a"], data=dict(EVERY["a"]["data"])), more("b", parent="t1_a")),
                      nested(dict(EVERY["c"], data=dict(EVERY["c"]["data"])), more(parent="t1_c")), EVERY["x"]]
        self.asked = []

        def get_json(address, deadline):
            parts = urlsplit(address)
            query = parse_qs(parts.query)
            if parts.path == "/api/morechildren.json":
                children = query["children"][0].split(",")
                self.asked.append(children)
                if set(children) & set(failing):
                    raise fetch.Unreadable("could not load the page: HTTP 403")
                things = [json.loads(json.dumps(every[c])) for c in children if c in every][:full]
                things += [more(c) for c in children if c in stub_for]
                return {"json": {"errors": [], "data": {"things": things}}}
            if found := re.fullmatch(r"/r/sub/comments/p1/_/(?:([a-z0-9]+)/)?\.json", parts.path):
                if found.group(1) == "c":
                    return [LINK, {"kind": "Listing", "data": {"children": [nested(json.loads(json.dumps(every["c"])), every["d"])]}}]
                if found.group(1):
                    node = json.loads(json.dumps(every[found.group(1)]))
                    return [LINK, {"kind": "Listing", "data": {"children": [node]}}]
                return [LINK, {"kind": "Listing", "data": {"children": json.loads(json.dumps(top))}}]
            raise AssertionError(f"unexpected address {address}")

        return mock.patch.multiple(reddit, get_json=mock.Mock(side_effect=get_json), PAUSE=0)

    def lines(self, text):
        return [line for line in text.splitlines() if line.lstrip().startswith("- u/")]

    def test_thread_has_every_comment_with_its_numbers(self):
        with self.reddit():
            page = reddit.fetch_reddit("https://www.reddit.com/r/sub/comments/p1/")
        self.assertEqual(page["url"], "https://www.reddit.com/r/sub/comments/p1/a_post/")
        self.assertEqual(page["title"], "A post : r/sub")
        text = page["text"]
        self.assertIn("r/sub · u/op · 42 points · 6 comments (Reddit's count) · posted 2026-12-10T08:15:27Z", text)
        self.assertIn("Post body", text)
        self.assertIn("## Comments: 5 shown, sorted by top\n", text)
        self.assertEqual(self.lines(text), [
            "- u/ann · 10 points · 2026-12-10T10:00:00Z · id a · OP",
            "  - u/bob · 3 points · 2026-12-10T10:00:00Z · id b",
            "- u/cat · score hidden · 2026-12-10T10:00:00Z · id c",
            "  - u/dan · -2 points · 2026-12-10T10:00:00Z · id d",
            "- u/[deleted] · 1 points · 2026-12-10T10:00:00Z · id x",
        ])

    def test_comments_left_out_of_a_full_answer_are_asked_for_again(self):
        extra = {name: comment(name, "t1_a", "eve", 1, f"Reply {name}") for name in "efgh"}
        top = [nested(json.loads(json.dumps(EVERY["a"])), more("b", "e", "f", "g", "h", parent="t1_a"))]
        with self.reddit(top=top, every=extra, full=3):
            text = reddit.fetch_reddit("https://www.reddit.com/r/sub/comments/p1/")["text"]
        self.assertEqual(re.findall(r"· id (\w+)", text), ["a", "b", "e", "f", "g", "h"])
        # g and h are asked for again together; that answer isn't full, and it has them.
        self.assertEqual(self.asked, [["b", "e", "f", "g", "h"], ["g", "h"]])
        self.assertNotIn("not loaded", text)

    def test_comments_gone_from_reddit_are_counted_not_listed(self):
        top = [nested(json.loads(json.dumps(EVERY["a"])), more("b", "r", parent="t1_a"))]
        with self.reddit(top=top):
            text = reddit.fetch_reddit("https://www.reddit.com/r/sub/comments/p1/")["text"]
        self.assertIn("## Comments: 2 shown, sorted by top, 1 more gone from Reddit (removed or deleted, listed at the end)\n", text)
        self.assertTrue(text.endswith("Gone from Reddit (an archive such as Arctic Shift may still have them): r"))
        self.assertEqual(self.asked, [["b", "r"], ["r"]])

    def test_a_comment_left_out_of_two_full_answers_is_asked_for_on_its_own(self):
        extra = {name: comment(name, "t1_a", "eve", 1, f"Reply {name}") for name in "efgh"}
        top = [nested(json.loads(json.dumps(EVERY["a"])), more("b", "e", "f", "g", "h", parent="t1_a"))]
        with self.reddit(top=top, every=extra, full=1), mock.patch.object(reddit, "FULL", 1):
            text = reddit.fetch_reddit("https://www.reddit.com/r/sub/comments/p1/")["text"]
        self.assertEqual(re.findall(r"· id (\w+)", text), ["a", "b", "e", "f", "g", "h"])
        self.assertEqual(self.asked, [["b", "e", "f", "g", "h"], ["e", "f", "g", "h"], ["f"], ["g"], ["h"]])

    def test_comments_that_could_not_be_read_are_listed_with_the_reason(self):
        with self.reddit(failing={"b"}):
            text = reddit.fetch_reddit("https://www.reddit.com/r/sub/comments/p1/")["text"]
        self.assertIn("## Comments: 4 shown, sorted by top, 1 not loaded (listed at the end)", text)
        self.assertTrue(text.endswith("Not loaded (could not load the page: HTTP 403): b"))

    def test_a_comment_that_only_comes_back_as_a_stub_is_given_up(self):
        top = [nested(json.loads(json.dumps(EVERY["a"])), more("b", "s", parent="t1_a"))]
        with self.reddit(top=top, stub_for={"s"}):
            text = reddit.fetch_reddit("https://www.reddit.com/r/sub/comments/p1/")["text"]
        self.assertIn("Not loaded (Reddit answered only with a stub): s", text)
        self.assertLessEqual(len(self.asked), 4)
        self.assertIn("## Comments: 2 shown, sorted by top, 1 not loaded", text)

    def test_each_comment_is_shown_once(self):
        # The stub lists a comment the page already has, and the answer repeats it.
        top = [nested(json.loads(json.dumps(EVERY["a"])), more("a", "b", parent="t1_a"))]
        with self.reddit(top=top):
            text = reddit.fetch_reddit("https://www.reddit.com/r/sub/comments/p1/")["text"]
        self.assertEqual(re.findall(r"· id (\w+)", text), ["a", "b"])

    def test_comment_link_shows_that_comments_thread(self):
        with self.reddit():
            text = reddit.fetch_reddit("https://www.reddit.com/r/sub/comments/p1/comment/c/")["text"]
        self.assertIn("Showing the thread under comment c.", text)
        self.assertEqual(re.findall(r"· id (\w+)", text), ["c", "d"])

    def test_listing(self):
        posts = [{"kind": "t3", "data": {"id": name, "title": f"Title {name}", "subreddit": "sub", "author": f"u{name}", "score": score,
                                         "num_comments": score * 2, "created_utc": 1796890527, "permalink": f"/r/sub/comments/{name}/t/",
                                         "is_self": True, "stickied": name == "p1", "promoted": name == "ad"}}
                 for name, score in [("p1", 5), ("ad", 0), ("p2", 1)]]
        page = {"kind": "Listing", "data": {"after": "t3_p2", "children": posts}}
        with mock.patch.object(reddit, "get_json", return_value=page) as get_json:
            text = reddit.fetch_reddit("https://www.reddit.com/r/sub/new/")["text"]
        self.assertIn("old.reddit.com/r/sub/new/.json?limit=100", get_json.call_args[0][0])
        self.assertIn("1. Title p1\n   id p1 · u/up1 · 5 points · 10 comments · 2026-12-10T08:15:27Z · pinned", text)
        self.assertIn("2. Title p2\n   id p2 · u/up2 · 1 points · 2 comments", text)
        self.assertNotIn("Title ad", text)
        self.assertIn("Next page: https://www.reddit.com/r/sub/new/?limit=100&after=t3_p2&count=2", text)

    def test_since_takes_durations_times_and_dates(self):
        with mock.patch.object(reddit.time, "time", return_value=1797200000):
            self.assertEqual(reddit.parse_since("24h"), 1797200000 - 86400)
            self.assertEqual(reddit.parse_since("90m"), 1797200000 - 5400)
            self.assertEqual(reddit.parse_since("1w"), 1797200000 - 604800)
        self.assertEqual(reddit.parse_since("2026-12-13T08:00:00Z"), 1797148800)
        self.assertEqual(reddit.parse_since("2026-12-13"), 1797120000)
        self.assertEqual(reddit.parse_since("1797148800"), 1797148800)
        self.assertIn("isn't a time", reddit.fetch_reddit("https://www.reddit.com/r/sub/new/?since=yesterday")["text"])

    def listing_pages(self, items, per_page=2):
        """A fake /new/ or /comments/ listing of `items` (newest first), `per_page` a page."""
        def get_json(address, deadline):
            after = parse_qs(urlsplit(address).query).get("after", [None])[0]
            at = 0 if after is None else next(n for n, item in enumerate(items) if item["data"]["name"] == after) + 1
            chunk = items[at:at + per_page]
            more = at + per_page < len(items)
            return {"kind": "Listing", "data": {"after": chunk[-1]["data"]["name"] if more else None, "children": chunk}}
        return mock.patch.multiple(reddit, get_json=mock.Mock(side_effect=get_json), PAUSE=0)

    def test_posts_since_read_back_page_by_page_to_the_time(self):
        def post(name, created, score, **more):
            return {"kind": "t3", "data": {"id": name, "name": f"t3_{name}", "title": f"Title {name}", "subreddit": "sub", "author": "a",
                                           "score": score, "num_comments": 0, "created_utc": created, "permalink": f"/r/sub/comments/{name}/t/",
                                           "is_self": True, **more}}
        items = [post("old_pin", 100, 9, stickied=True), post("p3", 1000, 1), post("p2", 900, 5), post("p1", 800, 3), post("p0", 100, 7)]
        with self.listing_pages(items), mock.patch.object(reddit.time, "time", return_value=1050):
            newest = reddit.fetch_reddit("https://www.reddit.com/r/sub/new/?since=5m")["text"]
            top = reddit.fetch_reddit("https://www.reddit.com/r/sub/top/?since=5m")["text"]
        self.assertTrue(newest.startswith("## 3 posts since 1970-01-01T00:12:30Z, newest first."))
        self.assertEqual(re.findall(r"^\d+\. Title (\w+)", newest, re.M), ["p3", "p2", "p1"])
        self.assertEqual(re.findall(r"^\d+\. Title (\w+)", top, re.M), ["p2", "p1", "p3"])
        self.assertNotIn("reach back", newest)

    def test_a_listing_reddit_cuts_off_says_how_far_back_it_reaches(self):
        items = [{"kind": "t1", "data": {"id": f"c{n}", "name": f"t1_c{n}", "link_id": "t3_p1", "link_title": "A post", "link_author": "op",
                                         "link_permalink": "https://old.reddit.com/r/sub/comments/p1/a_post/", "parent_id": "t3_p1",
                                         "author": "ann", "score": 1, "created_utc": 2000 - n, "body": f"Comment {n}", "subreddit": "sub"}}
                 for n in range(1000)]
        with self.listing_pages(items, per_page=100), mock.patch.object(reddit.time, "time", return_value=2000 + 3600):
            text = reddit.fetch_reddit("https://www.reddit.com/r/sub/comments/?since=24h")["text"]
        self.assertIn("## 1000 comments since", text)
        self.assertIn("Reddit lists only the newest ~1,000 comments, and these reach back to 1970-01-01T00:16:41Z, 1.3 h", text)

    def test_comment_stream_is_grouped_by_thread(self):
        def item(name, link, created, parent=None):
            return {"kind": "t1", "data": {"id": name, "name": f"t1_{name}", "link_id": f"t3_{link}", "link_title": f"Post {link}",
                                           "link_author": "op", "link_permalink": f"https://old.reddit.com/r/sub/comments/{link}/t/",
                                           "parent_id": parent or f"t3_{link}", "author": "ann", "score": 2, "created_utc": created,
                                           "body": f"Body {name}", "subreddit": "sub"}}
        items = [item("c4", "pb", 400, "t1_c2"), item("c3", "pa", 300), item("c2", "pb", 200), item("c1", "pb", 100)]
        with self.listing_pages(items, per_page=10), mock.patch.object(reddit.time, "time", return_value=450):
            text = reddit.fetch_reddit("https://www.reddit.com/r/sub/comments/?since=5m")["text"]
        self.assertTrue(text.startswith("## 3 comments since 1970-01-01T00:02:30Z, in 2 threads."))
        self.assertEqual(re.findall(r"^### (.+)", text, re.M), ["Post pb", "Post pa"])
        self.assertIn("https://www.reddit.com/r/sub/comments/pb/t/ · 2 of these comments · thread by u/op", text)
        self.assertLess(text.index("id c2 · on the post"), text.index("id c4 · reply to c2"))
        self.assertNotIn("id c1", text)

    def test_thread_since_shows_new_comments_under_what_they_reply_to(self):
        newer = {"d": comment("d", "t1_c", "dan", -2, "Deep reply", created_utc=1797300000)}
        with self.reddit(every=newer), mock.patch.object(reddit.time, "time", return_value=1797300100):
            text = reddit.fetch_reddit("https://www.reddit.com/r/sub/comments/p1/?since=1h")["text"]
        self.assertIn("## Comments: 1 since 2026-12-15T01:01:40Z, of 5 in the thread", text)
        self.assertEqual(self.lines(text), [
            "- u/cat · score hidden · 2026-12-10T10:00:00Z · id c · earlier, shortened",
            "  - u/dan · -2 points · 2026-12-15T02:00:00Z · id d",
        ])

    def answer(self, pages):
        """Patch get_json to answer each path (without .json) from `pages`, and record the addresses asked for."""
        self.asked = []

        def get_json(address, deadline):
            self.asked.append(address)
            return pages[urlsplit(address).path.removesuffix(".json").rstrip("/")]

        return mock.patch.multiple(reddit, get_json=mock.Mock(side_effect=get_json), PAUSE=0)

    def test_user_page_lists_posts_and_comments(self):
        post = {"kind": "t3", "data": dict(LINK["data"]["children"][0]["data"], author="x")}
        reply = {"kind": "t1", "data": {"id": "k1", "author": "x", "score": 5, "created_utc": 1796890527, "parent_id": "t3_p1",
                                       "link_id": "t3_p1", "link_title": "A post", "subreddit": "sub", "body": "Hi there",
                                       "permalink": "/r/sub/comments/p1/a_post/k1/"}}
        with self.answer({"/user/x/overview": {"data": {"children": [reply, post], "after": "t1_k1"}}}):
            page = reddit.fetch_reddit("https://www.reddit.com/u/x/")
        self.assertEqual(page["title"], "u/x · posts and comments")
        self.assertIn('1. Comment on "A post" in r/sub\n   id k1 · u/x · 5 points · 2026-12-10T08:15:27Z · on the post', page["text"])
        self.assertIn("   Hi there", page["text"])
        self.assertIn("2. A post\n   id p1 · r/sub · u/x · 42 points", page["text"])
        self.assertIn("Next page: https://www.reddit.com/user/x/overview/?limit=100&after=t1_k1&count=2", page["text"])

    def test_domain_lists_the_posts_that_link_to_it(self):
        post = {"kind": "t3", "data": dict(LINK["data"]["children"][0]["data"], is_self=False, url="https://github.com/a/b")}
        with self.answer({"/domain/github.com/new": {"data": {"children": [post], "after": None}}}):
            page = reddit.fetch_reddit("https://www.reddit.com/domain/github.com/new/")
        self.assertEqual((page["url"], page["title"]), ("https://www.reddit.com/domain/github.com/new/", "links to github.com · new"))
        self.assertIn("   Link: https://github.com/a/b", page["text"])

    def test_subreddits_are_found_and_described(self):
        sub = {"display_name": "sub", "title": "Sub", "subscribers": 1200, "created_utc": 1796890527, "url": "/r/sub/",
               "public_description": "All about sub", "description": "Rule 1: be nice", "subreddit_type": "public"}
        with self.answer({"/subreddits/search": {"data": {"children": [{"kind": "t5", "data": sub}], "after": None}},
                          "/r/sub/about": {"kind": "t5", "data": sub}}):
            found = reddit.fetch_reddit("https://www.reddit.com/subreddits/search?q=sub")
            about = reddit.fetch_reddit("https://www.reddit.com/r/sub/about/")
        self.assertIn("1. r/sub: Sub\n   1200 members · created 2026-12-10T08:15:27Z\n   https://www.reddit.com/r/sub/\n   All about sub", found["text"])
        self.assertEqual(about["title"], "r/sub: Sub")
        self.assertIn("## Sidebar\n\nRule 1: be nice", about["text"])

    def test_posts_by_id(self):
        with self.answer({"/by_id/t3_p1,t3_p2": LINK}):
            page = reddit.fetch_reddit("https://www.reddit.com/by_id/t3_p1,p2/")
        self.assertIn("1. A post", page["text"])
        self.assertEqual(len(self.asked), 1)

    def test_other_addresses_are_left_to_fetch(self):
        with mock.patch.object(reddit, "get_json") as get_json:
            for address in ("https://example.com/r/sub/comments/p1/", "https://www.reddit.com/r/sub/wiki/index", "https://www.reddit.com/r/sub/search?q=x"):
                self.assertIsNone(reddit.fetch_reddit(address))
        get_json.assert_not_called()


BOT_CHECK = (b'<form method="GET" action="/checked"><input type="hidden" name="solution"></form><script>document.cookie = "passed=1";'
         b'document.addEventListener("DOMContentLoaded", async () => { const form = document.forms[0];'
         b'form.elements.namedItem("solution").value = await (async (e) => e + e)("ab"); form.requestSubmit() })</script>')


class Challenge(unittest.TestCase):
    def run_scripts(self, html):
        return fetch.run_scripts("https://site.test/checked", html)

    def test_solves_bot_check(self):
        self.assertEqual(self.run_scripts(BOT_CHECK.decode()), {"method": "GET", "url": "https://site.test/checked?solution=abab", "cookie": "passed=1"})

    def test_memory_is_limited(self):
        # Arrays are on the JavaScript heap; typed arrays are outside it.
        for script in ["const kept = []; for (;;) kept.push(new Array(1e6).fill(Math.random()))",
                       "const kept = []; for (;;) kept.push(new Uint8Array(5e7).fill(1))"]:
            with self.subTest(script):
                self.assertFalse(self.run_scripts(f"<script>{script}</script>"))
        self.assertLess(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss, fetch.CHALLENGE_KB)

    def test_time_is_limited(self):
        with mock.patch.object(fetch, "CHALLENGE_SECONDS", 1):
            self.assertIsNone(self.run_scripts("<script>for (;;);</script>"))

    def test_no_file_or_network_access_after_escaping_vm(self):
        html = ('<script>const host = document.constructor.constructor("return globalThis")(); const tried = [];'
                'try { host.Deno.readTextFileSync("/etc/hostname"); tried.push("read") } catch (e) { tried.push(e.name) }'
                'host.fetch("https://example.com/").then(() => tried.push("fetched"), (e) => tried.push(e.name)).then(() => location.href = "/?" + tried.join(","))</script>')
        self.assertEqual(self.run_scripts(html)["url"], "https://site.test/?NotCapable,NotCapable")


class Addresses(unittest.TestCase):
    def test_rejects_non_public_ips(self):
        for address in ["http://127.0.0.1/", "http://localhost:8080/", "http://10.0.0.1/", "http://172.17.0.1/", "http://192.168.1.1/",
                        "http://169.254.169.254/latest/meta-data/", "http://100.64.0.1/", "http://224.0.0.1/", "http://0.0.0.0/",
                        "http://[::1]/", "http://[::ffff:127.0.0.1]/", "http://[fe80::1]/", "http://[64:ff9b::7f00:1]/",
                        "http://[64:ff9b::a9fe:a9fe]/"]:
            with self.subTest(address), self.assertRaisesRegex(fetch.Unreadable, "is not a public address"):
                fetch.fetch(address)

    def test_accepts_public_ips(self):
        for ip in ["93.184.215.14", "2606:4700:4700::1111", "::ffff:8.8.8.8", "64:ff9b::808:808"]:
            with self.subTest(ip):
                self.assertTrue(fetch.public(ip))

    def test_rejects_non_http_urls(self):
        for address in ["file:///etc/passwd", "ftp://example.com/", "example.com", "http:///path", "http://example.com:99999/", ""]:
            with self.subTest(address), self.assertRaisesRegex(fetch.Unreadable, r"not an http\(s\) URL"):
                fetch.fetch(address)


class Site(http.server.BaseHTTPRequestHandler):
    """Local stand-in for a public website."""

    def do_GET(self):
        path, query = urlsplit(self.path).path, parse_qs(urlsplit(self.path).query)
        port = self.server.server_port
        agent = self.headers.get("user-agent") or ""
        if path == "/hop":
            self.answer(302, location="/page")
        elif path == "/loop":
            self.answer(302, location="/loop")
        elif path == "/away":
            self.answer(302, location=f"http://127.0.0.2:{port}/page")
        elif path == "/page":
            self.answer(200, b"<title>Arrived</title><p>Arrived</p>")
        elif path == "/checked":
            passed = query.get("solution") == ["abab"] and "passed=1" in (self.headers.get("cookie") or "")
            self.answer(200, b"<p>Welcome</p>" if passed else BOT_CHECK)
        elif path == "/shell":
            self.answer(200, b"<p>Welcome to the page</p>" if agent.startswith("Slackbot") else b"<nav>" + b'<a href="/page">Page</a>' * 10 + b"</nav><p>Loading...</p><script></script>")
        elif path == "/splash":
            self.answer(200, b"<p>Welcome to the page</p>" if agent.startswith("Slackbot") else b"<p>Checking</p><script></script>")
        elif path == "/anubis":
            self.answer(200, b'<script id="anubis_version">"v1"</script><p>Making sure you\'re not a bot!</p>' if "Mozilla" in agent else b"<p>Welcome</p>")
        elif path == "/previews":
            self.answer(200 if agent.startswith("Slackbot") else 403, b"<p>Welcome</p>")
        elif path == "/refused":
            self.answer(403 if "Safari" in agent else 200)
        elif path == "/picture":
            self.answer(200, b"\x89PNG", kind="image/png")
        elif path == "/search":
            self.answer(302, location="/page")
        elif path == "/drip":
            self.send_response(200)
            self.send_header("content-type", "text/html")
            self.end_headers()
            try:
                for _ in range(200):
                    self.wfile.write(b"<p>Drop</p>")
                    self.wfile.flush()
                    time.sleep(0.1)
            except OSError:
                pass
        else:
            self.answer(404, b"<p>Not here</p>")

    def answer(self, status, body=b"", kind="text/html", location=None):
        self.send_response(status)
        self.send_header("content-type", kind)
        if location:
            self.send_header("location", location)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class Fetching(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=cls.site.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.site.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.site.shutdown()
        cls.site.server_close()

    def setUp(self):
        patch = mock.patch.object(fetch, "public", lambda ip: ip == "127.0.0.1")
        patch.start()
        self.addCleanup(patch.stop)

    def test_page(self):
        self.assertEqual(fetch.fetch(self.base + "/page"), {"url": self.base + "/page", "title": "Arrived", "text": "Arrived"})

    def test_redirects(self):
        self.assertEqual(fetch.fetch(self.base + "/hop")["url"], self.base + "/page")
        with self.assertRaisesRegex(fetch.Unreadable, "127.0.0.2 is not a public address"):
            fetch.fetch(self.base + "/away")
        with self.assertRaisesRegex(fetch.Unreadable, "too many redirects"):
            fetch.fetch(self.base + "/loop")

    def test_curl_uses_the_checked_ip(self):
        # curl can't resolve site.test without network.
        def getaddrinfo(host, port, **options):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))] if host == "site.test" else []

        with mock.patch.object(fetch.socket, "getaddrinfo", getaddrinfo):
            self.assertEqual(fetch.fetch(f"http://site.test:{self.site.server_port}/page")["text"], "Arrived")

    def test_bot_check(self):
        self.assertEqual(fetch.fetch(self.base + "/checked"), {"url": self.base + "/checked", "title": "", "text": "Welcome"})

    def test_short_page_with_links_is_not_a_bot_check(self):
        self.assertEqual(fetch.fetch(self.base + "/shell")["text"], "Loading...")
        self.assertEqual(fetch.links(b'<a href="/a">A</a><a href="#top">Top</a><a href=" ">None</a><a>None</a><a href="mailto:a@site.test">Mail</a>'), 1)

    def test_short_page_without_links_retries_as_link_previews(self):
        with mock.patch.object(fetch, "run_scripts") as solver:
            self.assertEqual(fetch.fetch(self.base + "/splash")["text"], "Welcome to the page")
            solver.assert_not_called()
        with mock.patch.object(fetch, "AGENTS", ()):
            self.assertEqual(fetch.fetch(self.base + "/splash")["text"], "Checking")
        with mock.patch.object(fetch, "FALLBACKS", False):
            self.assertEqual(fetch.fetch(self.base + "/splash")["text"], "Checking")

    def test_blocked_fetch_retries_as_link_previews(self):
        for path in ["/anubis", "/previews"]:
            with self.subTest(path):
                self.assertEqual(fetch.fetch(self.base + path)["text"], "Welcome")
        with self.assertRaisesRegex(fetch.Unreadable, "HTTP 403"):
            fetch.fetch(self.base + "/refused")
        with mock.patch.object(fetch, "AGENTS", ()), self.assertRaisesRegex(fetch.Unreadable, "blocked by a bot check"):
            fetch.fetch(self.base + "/anubis")

    def test_fallbacks_can_be_turned_off(self):
        with mock.patch.object(fetch, "FALLBACKS", False):
            self.assertEqual(fetch.fetch(self.base + "/anubis")["text"], "Making sure you're not a bot!")
            with self.assertRaisesRegex(fetch.Unreadable, "HTTP 403"):
                fetch.fetch(self.base + "/previews")

    def test_slow_page_times_out(self):
        with mock.patch.object(fetch, "TIMEOUT", 1), self.assertRaisesRegex(fetch.Unreadable, "timed out"):
            fetch.fetch(self.base + "/drip")

    def test_unreadable(self):
        with self.assertRaisesRegex(fetch.Unreadable, "HTTP 404"):
            fetch.fetch(self.base + "/missing")
        with self.assertRaisesRegex(fetch.Unreadable, "not a text page: image/png"):
            fetch.fetch(self.base + "/picture")


if __name__ == "__main__":
    unittest.main()
