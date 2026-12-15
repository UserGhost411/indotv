import os
import re
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

SOURCE_URL = "https://github.com/iptv-org/iptv/raw/refs/heads/master/streams/id.m3u"
OUTPUT_FILE = "indotv.m3u"
TIMEOUT_SECONDS = 10
MAX_WORKERS = 16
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
            # Flush incomplete previous entry if a new #EXTINF starts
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
            # Preserve any other comment/tag lines attached to the entry
            if current_extinf is not None:
                current_opts.append(line)
            continue

        # Stream URL line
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


def check_url(entry: dict) -> bool:
    headers = {"User-Agent": entry["user_agent"]}
    if entry["referrer"]:
        headers["Referer"] = entry["referrer"]

    # Try HEAD first; some HLS/origin servers reject HEAD (405/403), so fall back to GET
    for method in ("HEAD", "GET"):
        req = urllib.request.Request(entry["url"], headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
                status = getattr(resp, "status", None) or resp.getcode()
                if status == 200:
                    return True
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

    tmp_file = f"{OUTPUT_FILE}.tmp"
    with open(tmp_file, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(out_lines) + "\n")

    os.replace(tmp_file, OUTPUT_FILE)
    print(f"Checked {len(entries)} streams -> {alive_count} returned HTTP 200. Wrote {OUTPUT_FILE}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
