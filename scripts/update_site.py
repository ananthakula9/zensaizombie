#!/usr/bin/env python3
"""Refresh the ZensaiZombie page from his two public YouTube channels.

Runs in GitHub Actions every morning (see .github/workflows/daily-update.yml).
It does three things and nothing else:

  1. Reads the RSS feed of his main channel (@ZensaiZombie) and has his new
     uploads replace the cards in the main video grid, newest first, keeping
     MAX_CARDS of them.
  2. Reads the RSS feed of his second channel (@ZensaiExtra) and fills the
     "From my extras channel" grid, keeping MAX_EXTRA_CARDS of them.
  3. Reads the subscriber / video / total-view numbers from the main channel's
     About page and writes them into the stats block, with the checked-on date.

If the About page cannot be read, the stats and their dates are left exactly as
 they are, so the page never claims a date it did not verify. Everything else in
index.html is preserved byte for byte.

Usage:
  python scripts/update_site.py                    # update index.html in place
  python scripts/update_site.py --check            # report, write nothing
  python scripts/update_site.py --feed-file main.xml --extras-feed-file extra.xml
"""

from __future__ import annotations

import argparse
import html
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone

# The job runs at 02:30 UTC (08:00 IST), so the UTC date is the same day in
# India — the "checked on" dates stay in step with his own calendar.
LOCAL_TZ = timezone.utc

CHANNEL_HANDLE = "ZensaiZombie"
CHANNEL_ID = "UCJZ9Id60SrgKO5UBnkxM6hw"
EXTRAS_CHANNEL_ID = "UCKc7PcY9RU38-SvWsxAHvBA"

FEED_URL = f"https://www.youtube.com/feeds/videos.xml?channel_id={CHANNEL_ID}"
EXTRAS_FEED_URL = f"https://www.youtube.com/feeds/videos.xml?channel_id={EXTRAS_CHANNEL_ID}"
ABOUT_URL = f"https://www.youtube.com/@{CHANNEL_HANDLE}/about"

MAX_CARDS = 7
MAX_EXTRA_CARDS = 3
TIMEOUT = 30

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# The two grids are found by these exact markers.
GRID_OPEN = '<div class="video-grid">'
EXTRAS_GRID_OPEN = '<div class="video-grid" id="extras-videos">'
GRID_CLOSE = "\n        </div>"
CARD_SEP = "\n\n"
CARD_INDENT = " " * 10

NS = {"atom": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}


# --------------------------------------------------------------------------- #
# Fetching
# --------------------------------------------------------------------------- #
def fetch(url: str) -> str:
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"}
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        return response.read().decode("utf-8", "replace")


def read_feed(xml_text: str) -> list[dict]:
    """Newest-first list of {id, title, published} from a channel RSS feed."""
    root = ET.fromstring(xml_text)
    videos = []
    for entry in root.findall("atom:entry", NS):
        video_id = (entry.findtext("yt:videoId", default="", namespaces=NS) or "").strip()
        title = (entry.findtext("atom:title", default="", namespaces=NS) or "").strip()
        published = (entry.findtext("atom:published", default="", namespaces=NS) or "").strip()
        if not video_id or not title:
            continue
        try:
            when = datetime.fromisoformat(published.replace("Z", "+00:00"))
        except ValueError:
            when = datetime.now(timezone.utc)
        videos.append({"id": video_id, "title": title, "published": when})
    return videos


def read_stats(about_html: str) -> dict | None:
    """{'subs': '1.08K', 'videos': '12', 'views': '197,918'} — None if not found."""
    # The About page carries the real numbers in its aboutChannelViewModel block.
    block = about_html
    marker = about_html.find('aboutChannelViewModel":')
    if marker != -1:
        block = about_html[marker : marker + 2000]

    subs = re.search(r'subscriberCountText":"([^"]+?)\s*subscribers?"', block)
    views = re.search(r'viewCountText":"([\d,]+)\s*views?"', block)
    videos = re.search(r'videoCountText":"(\d+)\s*videos?"', block)
    if videos is None:  # fallback: the chip form, e.g. {"runs":[{"text":"12 videos"}]}
        videos = re.search(r'videoCountText":\{"runs":\[\{"text":"(\d+)', block)
    if not (subs and views and videos):
        return None
    return {
        "subs": subs.group(1).strip(),
        "videos": videos.group(1).strip(),
        "views": views.group(1).strip(),
    }


# --------------------------------------------------------------------------- #
# HTML helpers
# --------------------------------------------------------------------------- #
def esc(text: str) -> str:
    return html.escape(text, quote=True)


def video_card(video: dict) -> str:
    """The card markup, matching the hand-written cards already on the page."""
    video_id = video["id"]
    title = video["title"]
    display = title.replace("'", "\u2019")
    published = video["published"]
    iso = published.date().isoformat()
    pretty = f"{published.day} {published.strftime('%b %Y')}"
    return f"""<article class="video-card reveal">
            <div class="video-frame" data-video-id="{esc(video_id)}" data-video-title="{esc(title)}">
              <img
                src="https://i.ytimg.com/vi/{esc(video_id)}/hq720.jpg"
                srcset="https://i.ytimg.com/vi/{esc(video_id)}/hqdefault.jpg 480w, https://i.ytimg.com/vi/{esc(video_id)}/hq720.jpg 1280w"
                sizes="(min-width: 1024px) 30vw, (min-width: 640px) 45vw, 92vw"
                onerror="this.onerror=null;this.src='https://i.ytimg.com/vi/{esc(video_id)}/hqdefault.jpg';"
                alt="Thumbnail: {esc(title)}" loading="lazy" decoding="async" width="1280" height="720" />
              <button class="video-play" type="button" aria-label="Play: {esc(title)}">
                <span class="play-glyph" aria-hidden="true"></span>
              </button>
            </div>
            <div class="video-meta">
              <h3 class="video-title">{esc(display)}</h3>
              <p class="video-date"><time datetime="{iso}">{pretty}</time></p>
            </div>
          </article>"""


def split_grid(page: str, open_marker: str) -> tuple[int, int, list[str]]:
    """(start, end, cards) where page[start:end] is the grid's inner HTML.

    Each card is returned without its leading indentation, so it can be re-laid
    out with CARD_INDENT and CARD_SEP exactly as the page already writes them.
    """
    open_at = page.index(open_marker) + len(open_marker)
    close_at = page.index(GRID_CLOSE, open_at)
    inner = page[open_at:close_at]
    cards = re.findall(r'<article class="video-card reveal">.*?</article>', inner, re.S)
    return open_at, close_at, cards


def card_id(card: str) -> str | None:
    found = re.search(r'data-video-id="([^"]+)"', card)
    return found.group(1) if found else None


def update_grid(
    page: str, videos: list[dict], open_marker: str, max_cards: int
) -> tuple[str, list[str]]:
    """Newest feed order, new cards added, oldest cards dropped. Returns notes."""
    start, end, existing = split_grid(page, open_marker)
    by_id = {card_id(card): card for card in existing if card_id(card)}
    notes = []

    ordered, seen = [], set()
    for video in videos[:max_cards]:
        card = by_id.get(video["id"])
        if card is None:
            card = video_card(video)
            notes.append(f"added {video['id']} — {video['title']}")
        ordered.append(card)
        seen.add(video["id"])

    for card in existing:  # anything no longer in the feed keeps its place at the end
        video_id = card_id(card)
        if video_id and video_id not in seen:
            ordered.append(card)
            notes.append(f"dropped {video_id} (no longer in the feed)")

    ordered = ordered[:max_cards]
    inner = "".join(
        ("\n" if index == 0 else CARD_SEP) + CARD_INDENT + card
        for index, card in enumerate(ordered)
    )
    return page[:start] + inner + page[end:], notes


def update_stats(page: str, stats: dict, today: date) -> tuple[str, list[str]]:
    notes = []
    short = f"{today.day} {today.strftime('%b %Y')}"  # 28 Nov 2026
    long = f"{today.day} {today.strftime('%B %Y')}"  # 28 November 2026

    subs_pattern = re.compile(
        r'(class="stat-value">)([^<]+)(</p>\s*<p class="stat-label">Subscribers</p>)'
    )
    page, count = subs_pattern.subn(lambda m: m.group(1) + stats["subs"] + m.group(3), page, count=1)
    if count:
        notes.append(f"subscribers → {stats['subs']}")

    videos_pattern = re.compile(
        r'(class="stat-value">)(\d+)(</p>\s*<p class="stat-label">Videos published</p>)'
    )
    page, count = videos_pattern.subn(
        lambda m: m.group(1) + stats["videos"] + m.group(3), page, count=1
    )
    if count:
        notes.append(f"videos → {stats['videos']}")

    views_pattern = re.compile(
        r'(class="stat-value">)([\d,]+)(</p>\s*<p class="stat-label">Total channel views</p>'
        r'\s*<p class="stat-note">As of )([^<]*)(</p>)'
    )
    page, count = views_pattern.subn(
        lambda m: m.group(1) + stats["views"] + m.group(3) + short + m.group(5), page, count=1
    )
    if count:
        notes.append(f"total views → {stats['views']}")

    # "See all N videos on YouTube"
    page, count = re.subn(
        r"(See all )\d+( videos on YouTube)", lambda m: m.group(1) + stats["videos"] + m.group(2), page
    )
    if count:
        notes.append(f"see-all → {stats['videos']} videos")

    # Every "checked on" date, now that the numbers really were checked.
    page, micro = re.subn(
        r"(Figures last checked )\d{1,2} [A-Z][a-z]{2} \d{4}", lambda m: m.group(1) + short, page
    )
    page, lead = re.subn(
        r"(Straight from my channel, )\d{1,2} [A-Z][a-z]+ \d{4}", lambda m: m.group(1) + long, page
    )
    page, footer = re.subn(
        r"(Channel figures checked )\d{1,2} [A-Z][a-z]{2} \d{4}", lambda m: m.group(1) + short, page
    )
    if micro + lead + footer:
        notes.append(f"dates → {short}")
    return page, notes


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def load_feed(path: str | None, url: str, label: str) -> list[dict] | None:
    try:
        if path:
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
        else:
            text = fetch(url)
        videos = read_feed(text)
    except Exception as error:
        print(f"warning: could not read the {label} feed ({error})", file=sys.stderr)
        return None
    if not videos:
        print(f"warning: the {label} feed had no videos", file=sys.stderr)
        return None
    return videos


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", default="index.html", help="page to update")
    parser.add_argument("--feed-file", help="read the main RSS feed from a file (testing)")
    parser.add_argument("--extras-feed-file", help="read the extras RSS feed from a file (testing)")
    parser.add_argument("--about-file", help="read the About page from a file (testing)")
    parser.add_argument("--check", action="store_true", help="report changes, write nothing")
    args = parser.parse_args()

    try:
        with open(args.file, encoding="utf-8") as handle:
            original = handle.read()
    except OSError as error:
        print(f"error: cannot read {args.file}: {error}", file=sys.stderr)
        return 1

    notes: list[str] = []

    main_videos = load_feed(args.feed_file, FEED_URL, "main channel")
    if not main_videos:
        print("error: the main channel feed could not be read; leaving the page alone", file=sys.stderr)
        return 1

    page, grid_notes = update_grid(original, main_videos, GRID_OPEN, MAX_CARDS)
    notes += grid_notes

    extras_videos = load_feed(args.extras_feed_file, EXTRAS_FEED_URL, "extras channel")
    if extras_videos and EXTRAS_GRID_OPEN in page:
        page, extras_notes = update_grid(page, extras_videos, EXTRAS_GRID_OPEN, MAX_EXTRA_CARDS)
        notes += [f"extras: {note}" for note in extras_notes]
    elif extras_videos:
        print("warning: no extras grid on the page; extras uploads skipped", file=sys.stderr)

    try:
        about_html = (
            open(args.about_file, encoding="utf-8").read() if args.about_file else fetch(ABOUT_URL)
        )
        stats = read_stats(about_html)
    except Exception as error:
        print(f"warning: could not read the About page ({error}); stats left unchanged", flush=True)
        stats = None

    if stats:
        page, stat_notes = update_stats(page, stats, datetime.now(LOCAL_TZ).date())
        notes += stat_notes
    else:
        print("warning: channel numbers not parsed; stats and dates left unchanged", flush=True)

    if page == original:
        print("Page already up to date — nothing to publish.")
        return 0

    for note in notes:
        print(f"  - {note}")

    if args.check:
        print("--check: not writing.")
        return 0

    with open(args.file, "w", encoding="utf-8") as handle:
        handle.write(page)
    print(f"Updated {args.file}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
