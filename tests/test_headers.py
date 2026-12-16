import json
import unittest
from unittest.mock import patch

import check_m3u


REFERRER = "https://www.rctiplus.com/"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"
EXTINF = '#EXTINF:-1 tvg-id="GTV.id@HD" tvg-logo="https://example.com/gtv.png",GTV'
URL = "https://example.com/live.m3u8"


def parse_entry(extinf=EXTINF, opts=()):
    _, entries = check_m3u.parse_m3u("\n".join(["#EXTM3U", extinf, *opts, URL]))
    return entries[0]


class HttpHeaderTests(unittest.TestCase):
    def test_vlc_options_are_written_in_all_three_formats(self):
        entry = parse_entry(opts=[
            f"#EXTVLCOPT:http-referrer={REFERRER}",
            f"#EXTVLCOPT:http-user-agent={USER_AGENT}",
        ])
        lines = check_m3u.format_entry(entry, {})
        self.assertEqual(lines, [
            EXTINF.replace(",GTV", f' http-referrer="{REFERRER}" http-user-agent="{USER_AGENT}",GTV'),
            f"#EXTVLCOPT:http-referrer={REFERRER}",
            f"#EXTVLCOPT:http-user-agent={USER_AGENT}",
            '#EXTHTTP:' + json.dumps({"Referer": REFERRER, "User-Agent": USER_AGENT}, separators=(",", ":")),
            URL,
        ])

    def test_inline_input_is_used_for_checks_and_other_output_formats(self):
        extinf = f'#EXTINF:-1 http-referrer="{REFERRER}" http-user-agent="{USER_AGENT}",GTV'
        entry = parse_entry(extinf)
        self.assertEqual(entry["referrer"], REFERRER)
        self.assertEqual(entry["user_agent"], USER_AGENT)
        lines = check_m3u.format_entry(entry, {})
        self.assertIn(f"#EXTVLCOPT:http-user-agent={USER_AGENT}", lines)
        self.assertEqual(json.loads(lines[-2][len("#EXTHTTP:"):]), entry["headers"])

    def test_json_input_is_used_for_checks_and_other_output_formats(self):
        entry = parse_entry(opts=[
            '#EXTHTTP:' + json.dumps({"referer": REFERRER, "user-agent": USER_AGENT}),
        ])
        self.assertEqual(entry["headers"], {"Referer": REFERRER, "User-Agent": USER_AGENT})
        lines = check_m3u.format_entry(entry, {})
        self.assertIn(f'http-referrer="{REFERRER}"', lines[0])
        self.assertIn(f"#EXTVLCOPT:http-user-agent={USER_AGENT}", lines)

    def test_vlc_wins_over_json_then_inline_regardless_of_tag_order(self):
        extinf = '#EXTINF:-1 http-referrer="https://inline.example/" http-user-agent="Inline",GTV'
        opts = [
            '#EXTVLCOPT:http-referrer=https://vlc.example/',
            '#EXTHTTP:{"Referer":"https://json.example/","User-Agent":"JSON"}',
        ]
        for options in (opts, list(reversed(opts))):
            with self.subTest(options=options):
                entry = parse_entry(extinf, options)
                self.assertEqual(entry["referrer"], "https://vlc.example/")
                self.assertEqual(entry["user_agent"], "JSON")
                lines = check_m3u.format_entry(entry, {})
                self.assertIn('http-referrer="https://vlc.example/"', lines[0])
                self.assertIn('http-user-agent="JSON"', lines[0])

    def test_merges_json_tags_and_preserves_other_options(self):
        entry = parse_entry(opts=[
            '#EXTHTTP:{"Origin":"https://example.com","Cookie":"session=test"}',
            '#KODIPROP:inputstream=inputstream.adaptive',
            '#EXTVLCOPT:network-caching=1000',
            '#EXTHTTP:{"X-Token":"test","User-Agent":"Custom"}',
            f'#EXTVLCOPT:http-referrer={REFERRER}',
        ])
        lines = check_m3u.format_entry(entry, {})
        tags = [line for line in lines if line.startswith("#EXTHTTP:")]
        self.assertEqual(len(tags), 1)
        self.assertEqual(json.loads(tags[0][len("#EXTHTTP:"):]), {
            "Origin": "https://example.com", "Cookie": "session=test", "X-Token": "test",
            "User-Agent": "Custom", "Referer": REFERRER,
        })
        self.assertIn('#KODIPROP:inputstream=inputstream.adaptive', lines)
        self.assertIn('#EXTVLCOPT:network-caching=1000', lines)

    def test_no_explicit_headers_leaves_entry_unchanged(self):
        entry = parse_entry()
        self.assertEqual(entry["headers"], {})
        self.assertEqual(entry["user_agent"], check_m3u.DEFAULT_USER_AGENT)
        self.assertEqual(check_m3u.format_entry(entry, {}), [EXTINF, URL])

    def test_headers_do_not_leak_to_the_next_channel(self):
        content = '\n'.join([
            '#EXTM3U', EXTINF, '#EXTVLCOPT:http-user-agent=First', URL,
            '#EXTINF:-1,Second', 'https://example.com/second.m3u8',
        ])
        _, entries = check_m3u.parse_m3u(content)
        self.assertEqual(entries[0]["user_agent"], "First")
        self.assertEqual(entries[1]["headers"], {})
        self.assertIsNone(entries[1]["referrer"])
        self.assertEqual(entries[1]["user_agent"], check_m3u.DEFAULT_USER_AGENT)

    def test_repeated_processing_does_not_duplicate_attributes_or_tags(self):
        entry = parse_entry(
            '#EXTINF:-1 http-user-agent="Old" http-user-agent="Older",GTV',
            ['#EXTVLCOPT:http-user-agent=Current', '#EXTVLCOPT:http-user-agent=Current',
             '#EXTHTTP:{"User-Agent":"JSON"}'],
        )
        first = check_m3u.format_entry(entry, {})
        _, entries = check_m3u.parse_m3u("\n".join(["#EXTM3U", *first]))
        self.assertEqual(check_m3u.format_entry(entries[0], {}), first)
        self.assertEqual(first[0].count("http-user-agent="), 1)
        self.assertEqual(sum(line.startswith("#EXTHTTP:") for line in first), 1)
        self.assertEqual(sum(line.startswith("#EXTVLCOPT:http-user-agent=") for line in first), 1)

    def test_quoted_header_values_and_commas_round_trip(self):
        agent = 'Player/1.0 ("Windows", Custom) \\ Test'
        extinf = '#EXTINF:-1 group-title="Local, News" tvg-id="GTV.id@HD",GTV, Local'
        entry = parse_entry(extinf, ['#EXTHTTP:' + json.dumps({"User-Agent": agent})])
        lines = check_m3u.format_entry(entry, {"GTV.id": "https://example.com/logo.png"})
        self.assertTrue(lines[0].endswith(",GTV, Local"))
        self.assertIn('group-title="Local, News"', lines[0])
        self.assertIn('tvg-logo="https://example.com/logo.png"', lines[0])
        reparsed = parse_entry(lines[0], lines[1:-1])
        self.assertEqual(reparsed["user_agent"], agent)
        inline_only = parse_entry(lines[0])
        self.assertEqual(inline_only["user_agent"], agent)

    def test_malformed_json_does_not_break_parsing(self):
        for tag in ('#EXTHTTP:{bad}', '#EXTHTTP:[]', '#EXTHTTP:null', '#EXTHTTP:"string"'):
            with self.subTest(tag=tag):
                entry = parse_entry(opts=[tag, '#EXTVLCOPT:http-user-agent=Valid'])
                self.assertEqual(entry["headers"], {"User-Agent": "Valid"})
                self.assertEqual(sum(
                    line.startswith("#EXTHTTP:") for line in check_m3u.format_entry(entry, {})
                ), 1)

    def test_invalid_json_header_values_are_ignored(self):
        tag = '#EXTHTTP:' + json.dumps({
            "Referer": "https://example.com/\r\nX-Injected: bad", "User-Agent": None,
            "Invalid Name": "bad", "X-Object": {}, "Origin": "https://valid.example",
        })
        entry = parse_entry(opts=[tag])
        self.assertEqual(entry["headers"], {"Origin": "https://valid.example"})

    def test_json_headers_are_sent_when_checking_stream(self):
        expected = {"Referer": REFERRER, "User-Agent": USER_AGENT, "Origin": "https://example.com"}
        entry = parse_entry(opts=['#EXTHTTP:' + json.dumps(expected)])
        with patch("check_m3u.urllib.request.urlopen") as open_url:
            response = open_url.return_value.__enter__.return_value
            response.status = 200
            response.headers = {"Content-Type": "application/vnd.apple.mpegurl"}
            response.geturl.return_value = URL
            response.read.return_value = b'#EXTM3U\n#EXT-X-TARGETDURATION:10\n#EXTINF:9,\nsegment.ts\n'
            self.assertTrue(check_m3u.check_url(entry))
            request = open_url.call_args.args[0]
            actual = {name.lower(): value for name, value in request.header_items()}
            self.assertEqual(actual, {name.lower(): value for name, value in expected.items()})


if __name__ == "__main__":
    unittest.main()
