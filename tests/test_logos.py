import csv
import io
from pathlib import Path
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

import check_m3u


def logo_csv(*rows):
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["channel", "feed", "in_use", "tags", "width", "height", "format", "url"])
    writer.writerows(rows)
    return output.getvalue()


class LogoCsvTests(unittest.TestCase):
    def test_prefers_png_and_keeps_feed_specific_logos_separate(self):
        content = logo_csv(
            ["Channel.id", "", "TRUE", "", 512, 512, "SVG", "https://example.com/logo.svg"],
            ["Channel.id", "", "TRUE", "", 512, 512, "PNG", "https://example.com/logo.png"],
            ["Channel.id", "HD", "TRUE", "", 512, 512, "PNG", "https://example.com/hd.png"],
        )
        expected = {
            "Channel.id": "https://example.com/logo.png",
            "Channel.id@HD": "https://example.com/hd.png",
        }
        self.assertEqual(check_m3u.parse_logos(content), expected)
        self.assertEqual(check_m3u.parse_logos("\ufeff" + content), expected)

    def test_selection_is_stable_when_csv_rows_are_reordered(self):
        rows = [
            ["Channel.id", "", "TRUE", "", 512, 512, "PNG", "https://example.com/b.png"],
            ["Channel.id", "", "TRUE", "", 512, 512, "PNG", "https://example.com/a.png"],
        ]
        self.assertEqual(
            check_m3u.parse_logos(logo_csv(*rows)),
            check_m3u.parse_logos(logo_csv(*reversed(rows))),
        )

    def test_ignores_inactive_missing_or_unsafe_logos(self):
        rows = [
            ["Old.id", "", "FALSE", "", 1, 1, "PNG", "https://example.com/old.png"],
            ["", "", "TRUE", "", 1, 1, "PNG", "https://example.com/logo.png"],
        ]
        for url in (
            "", "file:///logo.png", "https://", "https://[invalid/logo.png",
            'https://example.com/logo.png"broken', "https://example.com/bad\nlogo.png",
        ):
            rows.append(["Bad.id", "", "TRUE", "", 1, 1, "PNG", url])
        self.assertEqual(check_m3u.parse_logos(logo_csv(*rows)), {})

    def test_accepts_quoted_csv_fields(self):
        url = "https://example.com/logo.png?size=512,512"
        content = logo_csv(["Channel.id", "", "TRUE", "color;horizontal", 512, 512, "PNG", url])
        self.assertEqual(check_m3u.parse_logos(content), {"Channel.id": url})

    def test_rejects_unexpected_csv_schema(self):
        with self.assertRaises(ValueError):
            check_m3u.parse_logos("<html>Service unavailable</html>")


class LogoAttributeTests(unittest.TestCase):
    def setUp(self):
        self.logos = {
            "Channel.id": "https://example.com/logo.png",
            "Channel.id@HD": "https://example.com/hd.png",
        }

    def test_exact_feed_match_takes_priority(self):
        line = '#EXTINF:-1 tvg-id="Channel.id@HD",Channel HD'
        self.assertEqual(
            check_m3u.add_logo(line, self.logos),
            '#EXTINF:-1 tvg-id="Channel.id@HD" tvg-logo="https://example.com/hd.png",Channel HD',
        )

    def test_falls_back_to_general_channel_logo(self):
        line = '#EXTINF:-1 tvg-id="Channel.id@SD",Channel'
        self.assertIn('tvg-logo="https://example.com/logo.png"', check_m3u.add_logo(line, self.logos))

    def test_preserves_existing_logo_and_is_idempotent(self):
        line = '#EXTINF:-1 tvg-id="Channel.id" tvg-logo="https://example.com/custom.png",Channel'
        self.assertEqual(check_m3u.add_logo(line, self.logos), line)
        line = '#EXTINF:-1 tvg-id="Channel.id",Channel'
        updated = check_m3u.add_logo(line, self.logos)
        self.assertEqual(check_m3u.add_logo(updated, self.logos), updated)

    def test_fills_empty_logo_without_duplicate_attribute(self):
        line = '#EXTINF:-1 tvg-id="Channel.id" tvg-logo="",Channel'
        result = check_m3u.add_logo(line, self.logos)
        self.assertEqual(result.count("tvg-logo="), 1)
        self.assertIn('tvg-logo="https://example.com/logo.png"', result)

    def test_preserves_commas_in_attributes_and_display_name(self):
        line = '#EXTINF:-1 group-title="News, Local" tvg-id="Channel.id@SD",Channel, Local'
        result = check_m3u.add_logo(line, self.logos)
        self.assertIn('group-title="News, Local"', result)
        self.assertTrue(result.endswith(",Channel, Local"))

    def test_unmatched_or_missing_ids_are_unchanged(self):
        for line in (
            '#EXTINF:-1 tvg-id="Unknown.id@HD",Unknown',
            '#EXTINF:-1 tvg-id="",Unknown',
            '#EXTINF:-1,Channel',
            'not an extinf line',
        ):
            with self.subTest(line=line):
                self.assertEqual(check_m3u.add_logo(line, self.logos), line)

    def test_does_not_use_a_different_feeds_logo(self):
        line = '#EXTINF:-1 tvg-id="Channel.id@SD",Channel'
        self.assertEqual(check_m3u.add_logo(line, {"Channel.id@HD": self.logos["Channel.id@HD"]}), line)


class LogoUpdateTests(unittest.TestCase):
    SOURCE = (
        '#EXTM3U\n#EXTINF:-1 tvg-id="Channel.id@SD",Channel\n'
        '#EXTVLCOPT:http-referrer=https://example.com/\nhttps://example.com/live.m3u8\n'
    )
    EXPECTED_WITHOUT_LOGO = (
        '#EXTM3U\n#EXTINF:-1 tvg-id="Channel.id@SD" http-referrer="https://example.com/",Channel\n'
        '#EXTVLCOPT:http-referrer=https://example.com/\n'
        '#EXTHTTP:{"Referer":"https://example.com/"}\nhttps://example.com/live.m3u8\n'
    )

    def run_update(self, logo_response):
        def fetch(url):
            if url == check_m3u.SOURCE_URL:
                return self.SOURCE
            self.assertEqual(url, check_m3u.LOGOS_URL)
            if isinstance(logo_response, Exception):
                raise logo_response
            return logo_response

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "playlist.m3u"
            with (
                patch.object(check_m3u, "OUTPUT_FILE", str(output)),
                patch.object(check_m3u, "fetch_source", side_effect=fetch) as fetch_mock,
                patch.object(check_m3u, "check_url", return_value=True),
                patch("sys.stdout", new_callable=io.StringIO),
                patch("sys.stderr", new_callable=io.StringIO) as stderr,
            ):
                self.assertEqual(check_m3u.main(), 0)
                self.assertEqual(fetch_mock.call_count, 2)
                return output.read_text(encoding="utf-8"), stderr.getvalue()

    def test_update_writes_logos_and_preserves_stream_options(self):
        content = logo_csv([
            "Channel.id", "", "TRUE", "", 512, 512, "PNG", "https://example.com/logo.png"
        ])
        output, warning = self.run_update(content)
        self.assertIn('tvg-logo="https://example.com/logo.png"', output)
        self.assertIn("#EXTVLCOPT:http-referrer=https://example.com/", output)
        self.assertIn("https://example.com/live.m3u8\n", output)
        self.assertEqual(warning, "")

    def test_logo_download_failure_does_not_stop_playlist_update(self):
        output, warning = self.run_update(urllib.error.URLError("Unavailable"))
        self.assertEqual(output, self.EXPECTED_WITHOUT_LOGO)
        self.assertIn("Could not load channel logos", warning)

    def test_invalid_logo_csv_does_not_stop_playlist_update(self):
        output, warning = self.run_update("<html>Unavailable</html>")
        self.assertEqual(output, self.EXPECTED_WITHOUT_LOGO)
        self.assertIn("Could not load channel logos", warning)


if __name__ == "__main__":
    unittest.main()
