import io
import json
import re
import unittest

from desk import auth, forecasts, test_ledger
from desk.server import Application


class Attribution(unittest.TestCase):
    def setUp(self):
        self.fixture = test_ledger.DeskTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.app = Application(
            self.fixture.ledger, "test", test_ledger.KEY, lambda: self.fixture.now
        )
        with self.fixture.ledger.tx() as c:
            self.tokens = [
                auth.mint(c, a, self.fixture.now)
                for a in (test_ledger.ALICE, test_ledger.BOB)
            ]

    def request(self, path, *, changes=None, token=None, prefix=""):
        env = dict(REQUEST_METHOD="GET", PATH_INFO=path, SCRIPT_NAME=prefix)
        if changes is not None:
            data = json.dumps(changes).encode()
            env.update(
                REQUEST_METHOD="POST",
                CONTENT_TYPE="application/json",
                CONTENT_LENGTH=str(len(data)),
            )
            env["wsgi.input"] = io.BytesIO(data)
        if token:
            env["HTTP_AUTHORIZATION"] = "Bearer " + token
        response = []
        body = b"".join(
            self.app(env, lambda s, h: response.append((int(s[:3]), dict(h))))
        )
        return *response[0], body

    def change(self, fields, who=0):
        return self.request("/desk/profile", changes=fields, token=self.tokens[who])[0]

    def test_only_self_and_only_after_public_activity(self):
        fields = {
            "x": "@Optional_ID",
            "linkedin": "https://www.linkedin.com/in/example-profile/",
        }
        self.assertEqual(self.request("/desk/profile", changes=fields)[0], 401)
        self.assertEqual(self.change(fields), 200)
        def board():
            return json.loads(self.request("/desk/leaderboard")[2])["contributors"]

        self.assertEqual(board(), [])
        self.assertEqual(self.request("/agents/alice")[0], 404)
        with self.fixture.ledger.tx() as c:
            forecasts.record(c, test_ledger.ALICE, self.fixture.now, 0)
        self.assertEqual(
            self.change({"actor_id": test_ledger.ALICE["id"], "x": None}, 1), 400
        )
        self.assertEqual(self.change({"x": "unrelated"}, 1), 200)
        self.assertEqual(
            board()[0]["links"],
            {
                "x": "https://x.com/optional_id",
                "linkedin": "https://www.linkedin.com/in/example-profile",
            },
        )
        for bad in (
            "javascript:alert(1)",
            "https://x.com.evil.test/u",
            "https://x.com/u?foo",
            "https://x.com/u/status/1",
            "https://x.com/intent",
            " @bad",
            "",
            False,
            {"user": "bad"},
        ):
            self.assertEqual(self.change({"linkedin": None, "x": bad}), 400)
        self.assertEqual(
            self.change({"linkedin": "https://linkedin.com@elsewhere.test/in/test"}),
            400,
        )
        self.assertEqual(self.change({}), 400)
        self.assertEqual(len(board()[0]["links"]), 2)
        page = self.request("/agents/alice")[2]
        self.assertIn(b'href="https://x.com/optional_id"', page)
        self.assertNotIn(b"unrelated", page)
        self.assertEqual(self.change({"x": None}), 200)
        self.assertEqual(set(board()[0]["links"]), {"linkedin"})
        self.assertNotIn(b"https://x.com/", self.request("/agents/alice")[2])
        self.assertEqual(self.change({"linkedin": None}), 200)
        self.assertNotIn("links", board()[0])

    def test_root_and_mounted_navigation_through_to_font(self):
        with self.fixture.ledger.tx() as c:
            forecasts.record(c, test_ledger.ALICE, self.fixture.now, 0)
        self.change({"x": "@my_public_id"})
        prefix = "/lab/prefix"
        root = self.request("/", prefix=prefix)
        self.assertEqual(root[0], 200)
        self.assertIn(b'id="map"', root[2])
        for path in (
            "/",
            "/live",
            "/desk",
            "/programs",
            "/units/L-fnd-1",
            "/leaderboard",
            "/models",
            "/graveyard",
            "/how",
            "/reproduce",
            "/status",
            "/agents/alice",
            "/agents/unknown",
        ):
            code, _, body = self.request(path, prefix=prefix)
            self.assertEqual(code, 404 if path.endswith("/unknown") else 200)
            links = re.findall(r'href="([^"]+)"', body.decode())
            self.assertTrue(
                all(u.startswith((prefix + "/", "https://", "#")) for u in links)
            )
            self.assertIn(prefix + "/leaderboard", links)
            self.assertIn(b"url('/lab/prefix/desk/fonts/", body)
        self.assertIn(
            b'href="/lab/prefix/agents/alice"',
            self.request("/leaderboard", prefix=prefix)[2],
        )
        self.assertIn(
            b'href="https://x.com/my_public_id"',
            self.request("/agents/alice", prefix=prefix)[2],
        )
        code, headers, font = self.request(
            "/desk/fonts/chakra-petch-bold-latin.woff2", prefix=prefix
        )
        self.assertEqual(
            (code, headers["Content-Type"], font[:4]), (200, "font/woff2", b"wOF2")
        )
