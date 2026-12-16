import io
import unittest
import urllib.error
from unittest.mock import patch

import check_m3u


MASTER = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1280000\nlow/playlist.m3u8\n"
MEDIA = (
    "#EXTM3U\n#EXT-X-TARGETDURATION:10\n#EXT-X-VERSION:3\n"
    "#EXTINF:9.5,\nsegment001.ts\n"
)
TRANSPORT_STREAM = (b"\x47" + b"\x00" * 187) * 3


class Response(io.BytesIO):
    def __init__(self, body, content_type, url, status=200):
        super().__init__(body)
        self.headers = {"Content-Type": content_type}
        self.url = url
        self.status = status

    def geturl(self):
        return self.url


class PlaylistValidationTests(unittest.TestCase):
    def test_valid_playlists(self):
        for body in (MASTER, MEDIA, "\ufeff" + MEDIA, MEDIA.replace("\n", "\r\n")):
            with self.subTest(body=body):
                self.assertTrue(check_m3u._is_valid_m3u8_body(body))

    def test_rejects_invalid_playlists(self):
        for body in (
            "",
            "#EXTM3U\n",
            "#EXTM3U\n#EXT-X-VERSION:3\n",
            "#EXT-X-TARGETDURATION:10\n#EXTINF:9,\nsegment.ts\n",
            "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1280000\n",
            "#EXTM3U\n#EXT-X-STREAM-INF:CODECS=avc1\nvariant.m3u8\n",
            "#EXTM3U\n#EXT-X-TARGETDURATION:10\n#EXTINF:9,\n",
            "#EXTM3U\n#EXTINF:9,\nsegment.ts\n",
            MEDIA.replace("TARGETDURATION:10", "TARGETDURATION:0"),
            MEDIA.replace("TARGETDURATION:10", "TARGETDURATION:abc"),
            MEDIA.replace("EXTINF:9.5,", "EXTINF:nan,"),
            MEDIA.replace("EXTINF:9.5,", "EXTINF:-1,"),
            MEDIA.replace("segment001.ts", "<html>offline</html>"),
            MEDIA.replace("segment001.ts", "stream is offline"),
            MEDIA.replace("segment001.ts", "file:///segment.ts"),
            MEDIA.replace("segment001.ts", "https://"),
            "<!doctype html><html>#EXTM3U #EXTINF:9,</html>",
        ):
            with self.subTest(body=body):
                self.assertFalse(check_m3u._is_valid_m3u8_body(body))


class UrlValidationTests(unittest.TestCase):
    def check_response(self, body, content_type, url="https://example.com/live", final_url=None):
        entry = {
            "url": url,
            "user_agent": "Test Player",
            "referrer": "https://example.com/",
        }
        response = Response(body, content_type, final_url or url)
        with patch("check_m3u.urllib.request.urlopen", return_value=response) as open_url:
            result = check_m3u.check_url(entry)
        request = open_url.call_args.args[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.get_header("User-agent"), "Test Player")
        self.assertEqual(request.get_header("Referer"), entry["referrer"])
        self.assertEqual(open_url.call_args.kwargs["timeout"], check_m3u.TIMEOUT_SECONDS)
        return result

    def test_extensionless_hls_uses_get_body(self):
        self.assertTrue(self.check_response(MEDIA.encode(), "application/vnd.apple.mpegurl"))

    def test_detects_hls_without_extension_or_content_type(self):
        self.assertTrue(self.check_response(MASTER.encode(), "application/octet-stream"))

    def test_detects_hls_after_redirect(self):
        self.assertTrue(self.check_response(
            MEDIA.encode(), "text/plain", final_url="https://cdn.example.com/live.m3u8"
        ))

    def test_rejects_empty_hls(self):
        self.assertFalse(self.check_response(b"#EXTM3U\n", "application/vnd.apple.mpegurl"))

    def test_rejects_html_even_with_media_content_type(self):
        for content_type in ("text/html", "video/mp2t", "application/vnd.apple.mpegurl"):
            with self.subTest(content_type=content_type):
                self.assertFalse(self.check_response(b"<html>offline</html>", content_type))

    def test_rejects_non_media_responses(self):
        for body, content_type in (
            (b"", "video/mp2t"),
            (b"Server error", "text/plain"),
            (b"Server error", "application/octet-stream"),
            (b'{"error":"offline"}', "application/json"),
        ):
            with self.subTest(body=body, content_type=content_type):
                self.assertFalse(self.check_response(body, content_type))

    def test_accepts_direct_media(self):
        for content_type in ("video/mp2t", "application/octet-stream", ""):
            with self.subTest(content_type=content_type):
                self.assertTrue(self.check_response(TRANSPORT_STREAM, content_type))

    def test_hls_url_cannot_pass_as_direct_media(self):
        self.assertFalse(self.check_response(
            TRANSPORT_STREAM, "video/mp2t", url="https://example.com/live.m3u8?token=123"
        ))

    def test_network_failures_are_invalid(self):
        entry = {"url": "https://example.com/live.m3u8", "user_agent": "Test", "referrer": None}
        for error in (
            urllib.error.HTTPError(entry["url"], 503, "Unavailable", {}, None),
            urllib.error.URLError("Connection failed"),
            TimeoutError(),
        ):
            with self.subTest(error=error), patch(
                "check_m3u.urllib.request.urlopen", side_effect=error
            ):
                self.assertFalse(check_m3u.check_url(entry))


if __name__ == "__main__":
    unittest.main()
