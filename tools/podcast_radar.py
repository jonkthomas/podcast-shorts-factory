"""Podcast Radar — find worthy TRENDING podcasts to clip, no API key needed.

The factory can only clip sources you already listed in config.yaml. This tool
answers the upstream question: WHICH podcasts deserve a slot? It searches
YouTube via yt-dlp (no key, no quota), keeps long-form uploads (podcast-shaped),
scores each by views-per-day velocity, aggregates by channel, and writes a
ranked `podcast-radar.md` plus ready-to-paste `scheduler.sources` lines.

Usage (from the repo root):
    ./.venv/bin/python tools/podcast_radar.py                     # keywords from trainer.niche
    ./.venv/bin/python tools/podcast_radar.py "ai agents" health  # explicit keywords
    ./.venv/bin/python tools/podcast_radar.py --days 30 --top 15

Scoring: views/day since upload (velocity beats raw views — a 2-week-old video
at 300k beats a 3-year-old one at 2M). Channel score = median velocity of its
matched uploads, so one fluke viral episode doesn't crown a dead channel.
"""
from __future__ import annotations

import argparse
import re
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from factory.config import cfg  # noqa: E402

MIN_PODCAST_SECONDS = 20 * 60          # long-form gate: >= 20 min reads "podcast"
SEARCH_PER_KEYWORD = 40                # flat search breadth per keyword


def _keywords(args_kw: list[str]) -> list[str]:
    if args_kw:
        return args_kw
    niche = str(cfg.get("trainer.niche", "") or "")
    # "viral podcast clips — money, business, health" -> topical tokens
    kws = [w.strip() for w in re.split(r"[,—-]", niche)
           if 2 < len(w.strip()) < 40 and "podcast" not in w.lower()]
    return kws[:6] or ["business", "health", "mindset"]


def _search(keyword: str, limit: int) -> list[dict]:
    """Flat yt-dlp search — fast, no key. Returns raw entries.

    Uses a results-page URL with sp=EgQIBBAB (YouTube's own "upload date:
    this month" + "duration: long >20min" filter) so recency and podcast
    shape are enforced server-side — plain ytsearch ranks by relevance and
    buries fresh uploads under years-old evergreens. ("ytsearchdate" was
    removed from 2026 yt-dlp.)"""
    import urllib.parse
    from yt_dlp import YoutubeDL
    q = urllib.parse.quote_plus(f"{keyword} podcast")
    url = f"https://www.youtube.com/results?search_query={q}&sp=EgQIBBAB"
    opts = {"quiet": True, "no_warnings": True, "extract_flat": "in_playlist",
            "skip_download": True, "playlist_items": f"1:{limit}"}
    with YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    return list(info.get("entries") or [])


def _enrich(url: str) -> dict | None:
    """Full metadata for one candidate (upload_date, views, channel, subs)."""
    from yt_dlp import YoutubeDL
    opts = {"quiet": True, "no_warnings": True, "skip_download": True}
    try:
        with YoutubeDL(opts) as ydl:
            return ydl.extract_info(url, download=False, process=False)
    except Exception:  # noqa: BLE001 - dead/region-locked videos are expected
        return None


def _days_since(upload_date: str | None) -> float | None:
    if not upload_date:
        return None
    try:
        dt = datetime.strptime(upload_date, "%Y%m%d").replace(tzinfo=timezone.utc)
        return max((datetime.now(timezone.utc) - dt).total_seconds() / 86400, 0.5)
    except ValueError:
        return None


def scan(keywords: list[str], max_age_days: int, enrich_top: int) -> list[dict]:
    """Search all keywords -> filter podcast-shaped -> enrich -> velocity rows."""
    seen: set[str] = set()
    flat: list[dict] = []
    for kw in keywords:
        print(f"[radar] searching: {kw!r}")
        for e in _search(kw, SEARCH_PER_KEYWORD):
            vid = e.get("id")
            dur = e.get("duration") or 0
            if not vid or vid in seen or dur < MIN_PODCAST_SECONDS:
                continue
            seen.add(vid)
            e["_kw"] = kw
            flat.append(e)
    # cheapest pre-rank: flat search often carries view_count — use it to pick
    # which candidates earn a full (slower) metadata fetch
    flat.sort(key=lambda e: e.get("view_count") or 0, reverse=True)

    rows: list[dict] = []
    for e in flat[:enrich_top]:
        info = _enrich(f"https://www.youtube.com/watch?v={e['id']}")
        if not info:
            continue
        age = _days_since(info.get("upload_date"))
        views = info.get("view_count") or 0
        if age is None or age > max_age_days or not views:
            continue
        rows.append({
            "title": (info.get("title") or "")[:90],
            "channel": info.get("channel") or info.get("uploader") or "?",
            "channel_url": info.get("channel_url") or info.get("uploader_url") or "",
            "subs": info.get("channel_follower_count") or 0,
            "views": views,
            "age_days": round(age, 1),
            "vpd": round(views / age),
            "dur_min": round((info.get("duration") or 0) / 60),
            "url": f"https://www.youtube.com/watch?v={e['id']}",
            "kw": e["_kw"],
        })
    return rows


def rank_channels(rows: list[dict]) -> list[dict]:
    by_ch: dict[str, list[dict]] = {}
    for r in rows:
        by_ch.setdefault(r["channel"], []).append(r)
    out = []
    for ch, vids in by_ch.items():
        out.append({
            "channel": ch,
            "channel_url": vids[0]["channel_url"],
            "subs": max(v["subs"] for v in vids),
            "n": len(vids),
            "median_vpd": round(statistics.median(v["vpd"] for v in vids)),
            "best": max(vids, key=lambda v: v["vpd"]),
        })
    out.sort(key=lambda c: c["median_vpd"], reverse=True)
    return out


def write_report(channels: list[dict], rows: list[dict], keywords: list[str],
                 top: int, dest: Path) -> None:
    lines = [f"# Podcast Radar — {datetime.now(timezone.utc):%Y-%m-%d}",
             f"Keywords: {', '.join(keywords)}  ·  "
             f"{len(rows)} podcast-shaped uploads scored\n",
             "## Channels worth clipping (by median views/day velocity)\n",
             "| # | Channel | Subs | Vids hit | Median views/day | Hottest upload |",
             "|---|---------|------|----------|------------------|----------------|"]
    for i, c in enumerate(channels[:top], 1):
        b = c["best"]
        lines.append(
            f"| {i} | [{c['channel']}]({c['channel_url']}) | {c['subs']:,} "
            f"| {c['n']} | {c['median_vpd']:,} "
            f"| [{b['title'][:50]}…]({b['url']}) ({b['vpd']:,}/day) |")
    lines += ["\n## Paste into config.yaml -> scheduler.sources\n", "```yaml"]
    for c in channels[:top]:
        if c["channel_url"]:
            lines.append(f'    - "{c["channel_url"]}/videos"   # {c["channel"]} '
                         f'(~{c["median_vpd"]:,} views/day)')
    lines += ["```", ""]
    dest.write_text("\n".join(lines), encoding="utf-8")
    print(f"[radar] wrote {dest}")


def main() -> None:
    p = argparse.ArgumentParser(description="Find trending podcasts to clip.")
    p.add_argument("keywords", nargs="*", help="topics (default: trainer.niche)")
    p.add_argument("--days", type=int, default=45,
                   help="only uploads newer than this (default 45)")
    p.add_argument("--top", type=int, default=12, help="channels to report")
    p.add_argument("--enrich", type=int, default=60,
                   help="max candidates to fetch full metadata for (default 60)")
    a = p.parse_args()

    kws = _keywords(a.keywords)
    rows = scan(kws, a.days, a.enrich)
    if not rows:
        print("[radar] nothing found — loosen --days or try other keywords")
        return
    channels = rank_channels(rows)
    write_report(channels, rows, kws, a.top, ROOT / "podcast-radar.md")
    for i, c in enumerate(channels[:a.top], 1):
        print(f"  {i:2}. {c['channel'][:40]:40} "
              f"~{c['median_vpd']:>9,} views/day  ({c['n']} vids, "
              f"{c['subs']:,} subs)")


if __name__ == "__main__":
    main()
