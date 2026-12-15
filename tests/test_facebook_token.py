"""
Tests de la verificación / resolución del Page Access Token de Facebook.
Correr con:  python -m unittest discover -s tests -v
No hacen llamadas reales a la Graph API (requests está mockeado).
"""
import unittest
from unittest import mock

import config
from publishers import facebook

PAGE_ID = "111"
USER_TOKEN = "USER_TOKEN"
PAGE_TOKEN = "PAGE_TOKEN"


def _resp(status=200, json_data=None, text=""):
    r = mock.Mock()
    r.status_code = status
    r.ok = 200 <= status < 300
    r.json.return_value = json_data or {}
    r.text = text or str(json_data)
    return r


class ResolvePageTokenTests(unittest.TestCase):
    def setUp(self):
        facebook._page_token_cache.clear()
        self._patches = [
            mock.patch.object(config, "META_ACCESS_TOKEN", USER_TOKEN),
            mock.patch.object(config, "FB_PAGE_ID", PAGE_ID),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        facebook._page_token_cache.clear()

    @mock.patch("publishers.facebook.requests.get")
    def test_page_token_is_used_as_is(self, get):
        get.return_value = _resp(json_data={"id": PAGE_ID, "name": "Ahora Noticias"})
        self.assertEqual(facebook.resolve_page_token(), USER_TOKEN)
        self.assertEqual(get.call_count, 1)  # no consulta /me/accounts

    @mock.patch("publishers.facebook.requests.get")
    def test_user_token_resolves_page_token_from_accounts(self, get):
        get.side_effect = [
            _resp(json_data={"id": "999", "name": "Esteban"}),
            _resp(json_data={"data": [
                {"id": "222", "name": "Otra", "access_token": "OTHER"},
                {"id": PAGE_ID, "name": "Ahora Noticias", "access_token": PAGE_TOKEN},
            ]}),
        ]
        with self.assertLogs("publishers.facebook", level="ERROR") as logs:
            token = facebook.resolve_page_token()
        self.assertEqual(token, PAGE_TOKEN)
        self.assertTrue(any("NO es un Page Access Token" in m for m in logs.output))
        self.assertIn("me/accounts", get.call_args_list[1].args[0])

    @mock.patch("publishers.facebook.requests.get")
    def test_accounts_pagination(self, get):
        get.side_effect = [
            _resp(json_data={"id": "999"}),
            _resp(json_data={"data": [{"id": "222", "access_token": "X"}],
                             "paging": {"next": "https://graph.facebook.com/next"}}),
            _resp(json_data={"data": [{"id": PAGE_ID, "access_token": PAGE_TOKEN}]}),
        ]
        self.assertEqual(facebook.resolve_page_token(), PAGE_TOKEN)

    @mock.patch("publishers.facebook.requests.get")
    def test_user_token_without_page_falls_back_to_original(self, get):
        get.side_effect = [
            _resp(json_data={"id": "999"}),
            _resp(json_data={"data": []}),
        ]
        with self.assertLogs("publishers.facebook", level="ERROR") as logs:
            token = facebook.resolve_page_token()
        self.assertEqual(token, USER_TOKEN)
        self.assertTrue(any("no se pudo obtener el Page Access Token" in m for m in logs.output))

    @mock.patch("publishers.facebook.requests.get")
    def test_me_error_keeps_original_token(self, get):
        get.return_value = _resp(status=400, json_data={"error": {"code": 190}})
        self.assertEqual(facebook.resolve_page_token(), USER_TOKEN)

    @mock.patch("publishers.facebook.requests.get")
    def test_network_exception_keeps_original_token(self, get):
        get.side_effect = Exception("timeout")
        self.assertEqual(facebook.resolve_page_token(), USER_TOKEN)

    @mock.patch("publishers.facebook.requests.get")
    def test_result_is_cached(self, get):
        get.return_value = _resp(json_data={"id": PAGE_ID})
        facebook.resolve_page_token()
        facebook.resolve_page_token()
        self.assertEqual(get.call_count, 1)

    @mock.patch("publishers.facebook.requests.get")
    def test_token_never_logged(self, get):
        get.side_effect = [
            _resp(json_data={"id": "999"}),
            _resp(json_data={"data": [{"id": PAGE_ID, "access_token": PAGE_TOKEN}]}),
        ]
        with self.assertLogs("publishers.facebook", level="DEBUG") as logs:
            facebook.resolve_page_token()
        joined = "\n".join(logs.output)
        self.assertNotIn(PAGE_TOKEN, joined)
        self.assertNotIn(USER_TOKEN, joined)


class PostLinkUsesResolvedTokenTests(unittest.TestCase):
    def setUp(self):
        facebook._page_token_cache.clear()
        facebook._page_token_cache["token"] = PAGE_TOKEN
        self._p = mock.patch.object(config, "FB_PAGE_ID", PAGE_ID)
        self._p.start()

    def tearDown(self):
        self._p.stop()
        facebook._page_token_cache.clear()

    @mock.patch("publishers.facebook.time.sleep")
    @mock.patch("publishers.facebook.requests.post")
    def test_photo_post_uses_page_token(self, post, _sleep):
        post.return_value = _resp(json_data={"id": "p1", "post_id": "111_p1"})
        pid = facebook.post_link(
            title="Titulo",
            wp_post_url="https://ahoranoticias.com.ar/nota",
            original_url="https://fuente.com/x",
            image_url="https://ahoranoticias.com.ar/img.jpg",
        )
        self.assertEqual(pid, "p1")
        first_call = post.call_args_list[0]
        self.assertTrue(first_call.args[0].endswith(f"/{PAGE_ID}/photos"))
        self.assertEqual(first_call.kwargs["data"]["access_token"], PAGE_TOKEN)

    @mock.patch("publishers.facebook.requests.post")
    def test_external_link_still_blocked(self, post):
        self.assertIsNone(facebook.post_link("t", "https://otro.com/x", "u", "img"))
        post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
