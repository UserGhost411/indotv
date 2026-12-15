import os
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

SOURCE_URL = "https://github.com/iptv-org/iptv/raw/refs/heads/master/streams/id.m3u"
OUTPUT_FILE = "indotv.m3u"
TIMEOUT_SECONDS = 10
MAX_WORKERS = 16
MAX_READ_BYTES = 65536
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


def parse_m3u(content: str):
    lines = content.splitlines()
    header = "#EXTM3U"
    entries = []

    current_extinf = None
    current_opts = []
    referrer = None
    user_agent = DEFAULT_USER_AGENT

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
            referrer = None
            user_agent = DEFAULT_USER_AGENT
            continue

        if line.startswith("#EXTVLCOPT:"):
            current_opts.append(line)
            opt_body = line[len("#EXTVLCOPT:") :]
            if opt_body.startswith("http-referrer="):
                val = opt_body[len("http-referrer=") :].strip()
                if val:
                    referrer = val
            elif opt_body.startswith("http-user-agent="):
                val = opt_body[len("http-user-agent=") :].strip()
                if val:
                    user_agent = val
            continue

        if line.startswith("#"):
            if current_extinf is not None:
                current_opts.append(line)
            continue

        if line.startswith(("http://", "https://")) and current_extinf is not None:
            entries.append(
                {
                    "extinf": current_extinf,
                    "opts": list(current_opts),
                    "url": line,
                    "referrer": referrer,
                    "user_agent": user_agent,
                }
            )
            current_extinf = None
            current_opts = []
            referrer = None
            user_agent = DEFAULT_USER_AGENT

    return header, entries


def _looks_like_hls(url: str, content_type: str) -> bool:
    clean_url = url.split("?", 1)[0].lower()
    ct = (content_type or "").lower()
    return (
        clean_url.endswith(".m3u8")
        or "mpegurl" in ct
        or "x-mpegurl" in ct
        or "vnd.apple.mpegurl" in ct
    )


def _is_valid_m3u8_body(sample: str) -> bool:
    text = sample.lstrip("\ufeff").strip()
    if not text:
        return False
    lowered = text.lower()
    if lowered.startswith(("<!doctype html", "<html", "<head", "<body", "<?xml")):
        return False
    has_header = "#extm3u" in lowered
    has_hls_tag = any(
        tag in lowered
        for tag in (
            "#ext-x-stream-inf",
            "#ext-x-targetduration",
            "#ext-x-media-sequence",
            "#ext-x-version",
            "#extinf",
        )
    )
    return has_header or has_hls_tag


def check_url(entry: dict) -> bool:
    headers = {"User-Agent": entry["user_agent"]}
    if entry["referrer"]:
        headers["Referer"] = entry["referrer"]

    url = entry["url"]

    if not _looks_like_hls(url, ""):
        for method in ("HEAD", "GET"):
            req = urllib.request.Request(url, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
                    status = getattr(resp, "status", None) or resp.getcode()
                    if status == 200:
                        ct = resp.headers.get("Content-Type", "")
                        if not _looks_like_hls(url, ct):
                            return True
                        body = resp.read(MAX_READ_BYTES).decode("utf-8", errors="replace")
                        return _is_valid_m3u8_body(body)
                    if method == "HEAD" and status in (403, 405):
                        continue
                    return False
            except urllib.error.HTTPError as exc:
                if method == "HEAD" and exc.code in (403, 405):
                    continue
                return False
            except (urllib.error.URLError, TimeoutError, OSError):
                return False
        return False

    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            if status != 200:
                return False
            body = resp.read(MAX_READ_BYTES).decode("utf-8", errors="replace")
            return _is_valid_m3u8_body(body)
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

    out_lines = [header]
    alive_count = 0

    for idx, entry in enumerate(entries):
        if valid_map.get(idx):
            alive_count += 1
            out_lines.append(entry["extinf"])
            out_lines.extend(entry["opts"])
            out_lines.append(entry["url"])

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
