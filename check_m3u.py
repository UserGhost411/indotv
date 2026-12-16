import csv
import io
import json
import math
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

SOURCE_URL = "https://github.com/iptv-org/iptv/raw/refs/heads/master/streams/id.m3u"
LOGOS_URL = "https://raw.githubusercontent.com/iptv-org/database/refs/heads/master/data/logos.csv"
OUTPUT_FILE = "indotv.m3u"
TIMEOUT_SECONDS = 10
MAX_WORKERS = 16
MAX_READ_BYTES = 65536
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

EXTINF_RE = re.compile(r'^(#EXTINF:(?:[^",]|"(?:\\.|[^"\\])*")*),(.*)$')
ATTRIBUTE_RE = re.compile(r'(?<!\S)([\w-]+)=("(?:\\.|[^"\\])*"|[^\s"]+)')


def _attribute_value(value: str) -> str:
    if value.startswith('"'):
        try:
            return json.loads(value)
        except ValueError:
            return value[1:-1]
    return value


def _store_header(headers: dict[str, str], name: str, value) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name):
        return
    if any((ord(char) < 32 and char != "\t") or ord(char) == 127 for char in value):
        return
    value = value.strip()
    if not value:
        return
    name = {"referer": "Referer", "referrer": "Referer", "user-agent": "User-Agent"}.get(name.lower(), name)
    for existing in list(headers):
        if existing.lower() == name.lower() and existing != name:
            del headers[existing]
    headers[name] = value


def read_http_headers(extinf: str, opts: list[str]) -> dict[str, str]:
    headers = {}
    option_names = {"http-referrer": "Referer", "http-user-agent": "User-Agent"}
    parts = EXTINF_RE.match(extinf)
    if parts:
        for attribute in ATTRIBUTE_RE.finditer(parts.group(1)):
            name = option_names.get(attribute.group(1).lower())
            if name:
                _store_header(headers, name, _attribute_value(attribute.group(2)))

    # Keep precedence fixed even when tags appear in a different order.
    for opt in opts:
        if opt.startswith("#EXTHTTP:"):
            try:
                values = json.loads(opt[len("#EXTHTTP:"):])
            except ValueError:
                continue
            if isinstance(values, dict):
                for name, value in values.items():
                    _store_header(headers, name, value)
    for opt in opts:
        if opt.startswith("#EXTVLCOPT:"):
            key, _, value = opt[len("#EXTVLCOPT:"):].partition("=")
            name = option_names.get(key.strip().lower())
            if name:
                _store_header(headers, name, value)
    return headers


def _set_inline_attribute(extinf: str, name: str, value: str) -> str:
    parts = EXTINF_RE.match(extinf)
    if not parts:
        return extinf
    metadata, title = parts.groups()
    matches = [match for match in ATTRIBUTE_RE.finditer(metadata) if match.group(1).lower() == name]
    attribute = f"{name}={json.dumps(value, ensure_ascii=False)}"
    if matches:
        for match in reversed(matches[1:]):
            metadata = metadata[:match.start()] + metadata[match.end():]
        first = matches[0]
        metadata = metadata[:first.start()] + attribute + metadata[first.end():]
    else:
        metadata += f" {attribute}"
    return f"{metadata},{title}"


def format_entry(entry: dict, logos: dict[str, str]) -> list[str]:
    extinf = add_logo(entry["extinf"], logos)
    headers = read_http_headers(entry["extinf"], entry["opts"])
    if not headers:
        return [extinf, *entry["opts"], entry["url"]]

    option_names = {"Referer": "http-referrer", "User-Agent": "http-user-agent"}
    opts = []
    for opt in entry["opts"]:
        if opt.startswith("#EXTHTTP:"):
            continue
        if opt.startswith("#EXTVLCOPT:"):
            key = opt[len("#EXTVLCOPT:"):].partition("=")[0].strip().lower()
            if key in option_names.values():
                continue
        opts.append(opt)
    for name, option in option_names.items():
        if name in headers:
            extinf = _set_inline_attribute(extinf, option, headers[name])
            opts.append(f"#EXTVLCOPT:{option}={headers[name]}")
    opts.append("#EXTHTTP:" + json.dumps(headers, ensure_ascii=False, separators=(",", ":")))
    return [extinf, *opts, entry["url"]]


def parse_m3u(content: str):
    lines = content.splitlines()
    header = "#EXTM3U"
    entries = []

    current_extinf = None
    current_opts = []

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue

        if line.startswith("#EXTM3U"):
            header = line
            continue

        if line.startswith("#EXTINF"):
            current_extinf = line
            current_opts = []
            continue

        if line.startswith("#"):
            if current_extinf is not None:
                current_opts.append(line)
            continue

        if line.startswith(("http://", "https://")) and current_extinf is not None:
            headers = read_http_headers(current_extinf, current_opts)
            entries.append(
                {
                    "extinf": current_extinf,
                    "opts": list(current_opts),
                    "url": line,
                    "referrer": headers.get("Referer"),
                    "user_agent": headers.get("User-Agent", DEFAULT_USER_AGENT),
                    "headers": headers,
                }
            )
            current_extinf = None
            current_opts = []

    return header, entries


def parse_logos(content: str) -> dict[str, str]:
    reader = csv.DictReader(io.StringIO(content.lstrip("\ufeff")), strict=True)
    required_columns = {"channel", "feed", "in_use", "format", "url"}
    if not required_columns.issubset(reader.fieldnames or []):
        raise ValueError("Logo CSV is missing required columns")

    logos = {}
    ranks = {}
    format_order = {"PNG": 0, "JPEG": 1, "JPG": 1, "WEBP": 2, "GIF": 3, "SVG": 4}
    for row in reader:
        channel = (row.get("channel") or "").strip()
        feed = (row.get("feed") or "").strip()
        url = (row.get("url") or "").strip()
        if not channel or (row.get("in_use") or "").strip().upper() != "TRUE":
            continue
        if not url or any(char.isspace() or char in '<>"' for char in url):
            continue
        try:
            parsed_url = urllib.parse.urlsplit(url)
        except ValueError:
            continue
        if parsed_url.scheme not in ("http", "https") or not parsed_url.netloc:
            continue

        key = f"{channel}@{feed}" if feed else channel
        rank = (format_order.get((row.get("format") or "").strip().upper(), 5), url)
        if key not in ranks or rank < ranks[key]:
            logos[key] = url
            ranks[key] = rank
    return logos


def add_logo(extinf: str, logos: dict[str, str]) -> str:
    parts = EXTINF_RE.match(extinf)
    if not parts:
        return extinf
    attributes = {
        match.group(1).lower(): _attribute_value(match.group(2))
        for match in ATTRIBUTE_RE.finditer(parts.group(1))
    }
    if attributes.get("tvg-logo", "").strip():
        return extinf
    if "tvg-id" not in attributes:
        return extinf

    channel_id = attributes["tvg-id"].strip()
    logo = logos.get(channel_id) or logos.get(channel_id.partition("@")[0])
    if not logo:
        return extinf
    return _set_inline_attribute(extinf, "tvg-logo", logo)


def _looks_like_hls(url: str, content_type: str) -> bool:
    clean_url = urllib.parse.urlsplit(url).path.lower()
    ct = (content_type or "").lower()
    return (
        clean_url.endswith((".m3u8", ".m3u"))
        or "mpegurl" in ct
        or "x-mpegurl" in ct
        or "vnd.apple.mpegurl" in ct
    )


def _is_valid_m3u8_body(sample: str) -> bool:
    lines = [line.strip() for line in sample.lstrip("\ufeff").splitlines() if line.strip()]
    if not lines or lines[0] != "#EXTM3U":
        return False

    pending_entry = None
    has_variant = False
    has_segment = False
    has_target_duration = False
    for line in lines[1:]:
        if line.startswith("#EXT-X-TARGETDURATION:"):
            value = line.partition(":")[2]
            if not value.isascii() or not value.isdigit() or int(value) <= 0:
                return False
            has_target_duration = True
        elif line.startswith("#EXT-X-STREAM-INF:"):
            attributes = line.partition(":")[2]
            if not re.search(r"(?:^|,)BANDWIDTH=[1-9][0-9]*(?:,|$)", attributes):
                return False
            pending_entry = "variant"
        elif line.startswith("#EXTINF:"):
            value, separator, _ = line.partition(":")[2].partition(",")
            try:
                duration = float(value)
            except ValueError:
                return False
            if not separator or not math.isfinite(duration) or duration < 0:
                return False
            pending_entry = "segment"
        elif not line.startswith("#"):
            if any(char.isspace() or char in '<>"' for char in line):
                return False
            try:
                reference = urllib.parse.urlsplit(line)
            except ValueError:
                return False
            if reference.scheme not in ("", "http", "https"):
                return False
            if reference.scheme and not reference.netloc:
                return False
            if pending_entry == "variant":
                has_variant = True
            elif pending_entry == "segment":
                has_segment = True
            else:
                return False
            pending_entry = None

    if has_variant:
        return not has_segment and not has_target_duration
    return has_target_duration and has_segment


def _is_valid_media_body(body: bytes, content_type: str) -> bool:
    sample = body.lstrip(b"\xef\xbb\xbf \t\r\n")
    if not sample or sample.startswith((b"<", b"{", b"[")):
        return False

    media_type = content_type.partition(";")[0].strip().lower()
    if media_type.startswith(("video/", "audio/")) or media_type in (
        "application/ogg",
        "application/vnd.ms-asf",
    ):
        return True

    if media_type not in ("", "application/octet-stream"):
        return False
    is_mpeg_ts = len(body) >= 3 * 188 and all(body[offset] == 0x47 for offset in (0, 188, 376))
    is_mp4 = len(body) >= 12 and body[4:8] in (b"ftyp", b"styp", b"moof")
    return is_mpeg_ts or is_mp4 or body.startswith((b"FLV\x01", b"OggS"))


def check_url(entry: dict) -> bool:
    headers = {"User-Agent": entry["user_agent"]}
    if entry["referrer"]:
        headers["Referer"] = entry["referrer"]
    headers.update(entry.get("headers", {}))

    url = entry["url"]
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            if status != 200:
                return False
            content_type = resp.headers.get("Content-Type", "")
            body = resp.read(MAX_READ_BYTES)
            text = body.decode("utf-8", errors="replace")
            if (
                _looks_like_hls(resp.geturl(), content_type)
                or _looks_like_hls(url, "")
                or text.lstrip("\ufeff \t\r\n").startswith("#EXTM3U")
            ):
                return _is_valid_m3u8_body(text)
            return _is_valid_media_body(body, content_type)
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def fetch_source(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": DEFAULT_USER_AGENT})
    with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
        status = getattr(resp, "status", None) or resp.getcode()
        if status != 200:
            raise RuntimeError(f"Failed to fetch source M3U: HTTP {status}")
        return resp.read().decode("utf-8", errors="replace")


def main() -> int:
    raw_content = fetch_source(SOURCE_URL)
    header, entries = parse_m3u(raw_content)

    if not entries:
        print("No stream entries parsed from source.", file=sys.stderr)
        return 1

    valid_map = {}
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        future_to_idx = {
            executor.submit(check_url, entry): idx
            for idx, entry in enumerate(entries)
        }
        for future in as_completed(future_to_idx):
            idx = future_to_idx[future]
            ok = False
            try:
                ok = future.result()
            except Exception:
                ok = False
            valid_map[idx] = ok

    try:
        logos = parse_logos(fetch_source(LOGOS_URL))
    except (urllib.error.URLError, TimeoutError, OSError, RuntimeError, csv.Error, ValueError) as exc:
        print(f"Could not load channel logos; continuing without added logos: {exc}", file=sys.stderr)
        logos = {}

    out_lines = [header]
    alive_count = 0

    for idx, entry in enumerate(entries):
        if valid_map.get(idx):
            alive_count += 1
            out_lines.extend(format_entry(entry, logos))

    if alive_count == 0:
        print("Zero valid streams found; refusing to overwrite output.", file=sys.stderr)
        return 1

    tmp_file = f"{OUTPUT_FILE}.tmp"
    with open(tmp_file, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(out_lines) + "\n")

    os.replace(tmp_file, OUTPUT_FILE)
    print(f"Checked {len(entries)} streams -> {alive_count} valid streams. Wrote {OUTPUT_FILE}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
