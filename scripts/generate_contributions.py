from __future__ import annotations

import argparse
import html
import os
import re
import subprocess
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from pathlib import Path


USER_AGENT = "gvbytes-contributions-svg/1.0"

# Dark-mode palette tuned to the GitHub Isometric Contributions aesthetic
BG_OUTER = "#161b22"
BG_PANEL = "#12161d"
BORDER_COLOR = "#30363d"
DIVIDER_COLOR = "#262c36"
TEXT_PRIMARY = "#f0f6fc"
TEXT_SECONDARY = "#8b949e"
TEXT_MUTED = "#7d8590"
ACCENT_GREEN = "#63c766"

# 2D heatmap fill colors (levels 0..4)
GRID_COLORS = {
    0: "#21262d",
    1: "#1b4721",
    2: "#2c6e34",
    3: "#469e4d",
    4: "#6dd46d",
}

# 3D isometric prism faces: (top, left, right) for levels 0..4
ISO_COLORS = {
    0: ("#212830", "#181e24", "#12161c"),
    1: ("#2b5e31", "#204925", "#153219"),
    2: ("#3e8a44", "#2f6e35", "#204e25"),
    3: ("#59ba5d", "#459849", "#2f7033"),
    4: ("#7ee67b", "#5cc45b", "#3f963f"),
}

MONTH_ABBR = [
    "", "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
]


def fetch_url(url: str) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except Exception:
        out = subprocess.check_output(
            ["curl", "-fsSL", "-H", "Cache-Control: no-cache", "-A", USER_AGENT, url],
            text=True,
            timeout=20,
        )
        return out


def parse_contributions_html(page_html: str) -> dict[str, tuple[int, int]]:
    id_map: dict[str, tuple[str, int]] = {}
    for m in re.finditer(r"<td\b([^>]*)>", page_html):
        attrs = m.group(1)
        dm = re.search(r'data-date="(\d{4}-\d{2}-\d{2})"', attrs)
        lm = re.search(r'data-level="(\d+)"', attrs)
        im = re.search(r'id="([^"]+)"', attrs)
        if dm and lm and im:
            id_map[im.group(1)] = (dm.group(1), int(lm.group(1)))

    days: dict[str, tuple[int, int]] = {}
    for m in re.finditer(r'<tool-tip\b[^>]*for="([^"]+)"[^>]*>(.*?)</tool-tip>', page_html, re.S):
        tid, txt = m.group(1), m.group(2).strip()
        if tid not in id_map:
            continue
        dt_str, lvl = id_map[tid]
        cm = re.search(r"(\d[\d,]*)\s+contribution", txt)
        cnt = int(cm.group(1).replace(",", "")) if cm else 0
        days[dt_str] = (cnt, lvl)

    # Fallback if any td had no matching tooltip
    for dt_str, lvl in id_map.values():
        if dt_str not in days:
            days[dt_str] = (0, lvl)

    return days


def fetch_profile_years(username: str) -> list[int]:
    now_year = datetime.now(timezone.utc).year
    try:
        profile_html = fetch_url(f"https://github.com/users/{username}/contributions")
        years = sorted({int(y) for y in re.findall(r'id="year-link-(\d{4})"', profile_html)})
        if years:
            return years
    except Exception:
        pass
    return list(range(now_year - 3, now_year + 1))


def collect_data(username: str) -> dict:
    rolling_html = fetch_url(f"https://github.com/users/{username}/contributions")
    rolling = parse_contributions_html(rolling_html)
    if not rolling:
        raise RuntimeError(f"Could not parse rolling contribution calendar for {username}")

    years = sorted({int(y) for y in re.findall(r'id="year-link-(\d{4})"', rolling_html)})
    if not years:
        end_y = date.fromisoformat(max(rolling.keys())).year
        years = list(range(end_y - 3, end_y + 1))

    all_days: dict[str, tuple[int, int]] = {}
    urls = [
        f"https://github.com/users/{username}/contributions?from={y}-01-01&to={y}-12-31"
        for y in years
    ]
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(urls)))) as pool:
        futures = [pool.submit(fetch_url, url) for url in urls]
        for fut in as_completed(futures):
            try:
                all_days.update(parse_contributions_html(fut.result()))
            except Exception:
                continue
    all_days.update(rolling)

    rolling_dates = sorted(rolling.keys())
    start_d = date.fromisoformat(rolling_dates[0])
    end_d = date.fromisoformat(rolling_dates[-1])

    # Build week columns starting from the Sunday on or before start_d
    first_sun = start_d - timedelta(days=(start_d.weekday() + 1) % 7)
    last_sat = end_d + timedelta(days=(5 - end_d.weekday()) % 7)
    total_weeks = ((last_sat - first_sun).days + 1) // 7

    weeks: list[list[dict | None]] = []
    for w in range(total_weeks):
        col: list[dict | None] = []
        for d in range(7):
            cur = first_sun + timedelta(days=w * 7 + d)
            iso = cur.isoformat()
            if iso in rolling:
                cnt, lvl = rolling[iso]
                col.append({"date": cur, "iso": iso, "count": cnt, "level": lvl})
            else:
                col.append(None)
        weeks.append(col)

    total_contribs = sum(cnt for cnt, _ in rolling.values())
    avg_per_day = total_contribs / max(1, len(rolling_dates))

    best_iso, (best_count, _) = max(rolling.items(), key=lambda kv: (kv[1][0], kv[0]))
    best_date = date.fromisoformat(best_iso)

    week_start = end_d - timedelta(days=(end_d.weekday() + 1) % 7)
    this_week = sum(
        cnt for iso, (cnt, _) in rolling.items()
        if date.fromisoformat(iso) >= week_start
    )

    # Compute all-time longest & current streaks up to end_d
    sorted_all = sorted(iso for iso in all_days if iso <= rolling_dates[-1])
    longest = 0
    longest_start: date | None = None
    longest_end: date | None = None
    cur_len = 0
    cur_s: str | None = None
    prev_d: date | None = None

    for iso in sorted_all:
        dt = date.fromisoformat(iso)
        cnt, _ = all_days[iso]
        if prev_d is not None and (dt - prev_d).days > 1:
            cur_len = 0
            cur_s = None
        if cnt > 0:
            if cur_len == 0:
                cur_s = iso
            cur_len += 1
            if cur_len >= longest:
                longest = cur_len
                longest_start = date.fromisoformat(cur_s)
                longest_end = dt
        else:
            cur_len = 0
            cur_s = None
        prev_d = dt

    curr_streak = 0
    curr_start: date | None = None
    curr_end: date | None = None
    idx = len(sorted_all) - 1
    if idx >= 0 and all_days[sorted_all[idx]][0] == 0:
        idx -= 1
    while idx >= 0 and all_days[sorted_all[idx]][0] > 0:
        dt = date.fromisoformat(sorted_all[idx])
        if curr_end is None:
            curr_end = dt
        elif (curr_start - dt).days > 1:
            break
        curr_start = dt
        curr_streak += 1
        idx -= 1

    return {
        "username": username,
        "weeks": weeks,
        "start_date": start_d,
        "end_date": end_d,
        "total": total_contribs,
        "avg_per_day": avg_per_day,
        "this_week": this_week,
        "week_start": week_start,
        "best_count": best_count,
        "best_date": best_date,
        "longest_streak": longest,
        "longest_start": longest_start,
        "longest_end": longest_end,
        "current_streak": curr_streak,
        "current_start": curr_start,
        "current_end": curr_end,
    }


def fmt_md(d: date) -> str:
    return f"{MONTH_ABBR[d.month]} {d.day}"


def fmt_mdy(d: date) -> str:
    return f"{MONTH_ABBR[d.month]} {d.day}, {d.year}"


def fmt_week_range(start_d: date, end_d: date) -> str:
    if start_d == end_d:
        return fmt_md(start_d)
    if start_d.month == end_d.month:
        return f"{MONTH_ABBR[start_d.month]} {start_d.day} \u2013 {end_d.day}"
    return f"{fmt_md(start_d)} \u2013 {fmt_md(end_d)}"


def fmt_streak_lines(start_d: date | None, end_d: date | None) -> tuple[str, str]:
    if not start_d or not end_d:
        return ("No active streak", "")
    if start_d == end_d:
        return (fmt_mdy(start_d), "")
    return (f"{fmt_mdy(start_d)} \u2013", fmt_mdy(end_d))


def prism_polygons(cx: float, cy: float, rx: float, ry: float, h: float, colors: tuple[str, str, str]) -> str:
    top_c, left_c, right_c = colors
    # Base diamond vertices: N, E, S, W
    # Top diamond vertices shifted by -h in Y
    nx, ny = cx, cy - ry - h
    ex, ey = cx + rx, cy - h
    sx, sy = cx, cy + ry - h
    wx, wy = cx - rx, cy - h

    # Bottom visible vertices (E, S, W)
    bex, bey = cx + rx, cy
    bsx, bsy = cx, cy + ry
    bwx, bwy = cx - rx, cy

    top_pts = f"{nx:.2f},{ny:.2f} {ex:.2f},{ey:.2f} {sx:.2f},{sy:.2f} {wx:.2f},{wy:.2f}"
    left_pts = f"{wx:.2f},{wy:.2f} {sx:.2f},{sy:.2f} {bsx:.2f},{bsy:.2f} {bwx:.2f},{bwy:.2f}"
    right_pts = f"{sx:.2f},{sy:.2f} {ex:.2f},{ey:.2f} {bex:.2f},{bey:.2f} {bsx:.2f},{bsy:.2f}"

    return (
        f'<polygon points="{left_pts}" fill="{left_c}" stroke="{left_c}" stroke-width="0.45" stroke-linejoin="round"/>'
        f'<polygon points="{right_pts}" fill="{right_c}" stroke="{right_c}" stroke-width="0.45" stroke-linejoin="round"/>'
        f'<polygon points="{top_pts}" fill="{top_c}" stroke="{top_c}" stroke-width="0.45" stroke-linejoin="round"/>'
    )


def render_svg(data: dict) -> str:
    width = 900
    height = 838

    weeks = data["weeks"]
    num_weeks = len(weeks)
    max_count = max(1, data["best_count"])

    # Compute flush isometric tessellation (zero gap between adjacent tiles)
    rx = 11.8
    ry = 6.2
    step_wx = rx
    step_wy = ry
    step_dx = -rx
    step_dy = ry

    cells_iso = []
    min_x = float("inf")
    max_x = float("-inf")
    min_y = float("inf")
    max_y = float("-inf")

    for w in range(num_weeks):
        for d in range(7):
            cell = weeks[w][d]
            if cell is None:
                continue
            cnt = cell["count"]
            lvl = cell["level"]
            if cnt == 0:
                bar_h = 4.6
            else:
                norm = (cnt / max_count) ** 0.72
                bar_h = 11.0 + norm * 88.0

            cx = w * step_wx + d * step_dx
            cy = w * step_wy + d * step_dy
            min_x = min(min_x, cx - rx)
            max_x = max(max_x, cx + rx)
            min_y = min(min_y, cy - ry - bar_h)
            max_y = max(max_y, cy + ry)
            cells_iso.append((cx, cy, bar_h, lvl))

    stage_top = 68.0
    stage_bottom = 456.0
    stage_left = 40.0
    stage_right = width - 40.0

    iso_w = max_x - min_x
    iso_h = max_y - min_y
    scale = min((stage_right - stage_left) / iso_w, (stage_bottom - stage_top) / iso_h, 1.15)

    tx = (stage_left + stage_right) / 2.0 - ((min_x + max_x) / 2.0) * scale
    ty = (stage_top + stage_bottom) / 2.0 - ((min_y + max_y) / 2.0) * scale

    iso_parts = [
        prism_polygons(cx, cy, rx, ry, bar_h, ISO_COLORS.get(lvl, ISO_COLORS[4]))
        for cx, cy, bar_h, lvl in cells_iso
    ]

    # Build 2D heatmap grid aligned to x=72..864 (53 weeks * 15px pitch - 3px = 792px)
    grid_x0 = 72
    grid_y0 = 666
    cell_sz = 12
    cell_gap = 3
    pitch = cell_sz + cell_gap
    if num_weeks > 53:
        grid_x0 = 864 - (num_weeks * pitch - cell_gap)

    grid_rects = []
    month_labels = []
    last_month = None
    last_label_x = -999

    for w, col in enumerate(weeks):
        x = grid_x0 + w * pitch
        # Find first valid cell in column for month transition label
        for cell in col:
            if cell is not None:
                m = cell["date"].month
                if m != last_month:
                    if w > 0 or cell["date"].day <= 7:
                        if x - last_label_x >= 32:
                            month_labels.append(
                                f'<text x="{x}" y="{grid_y0 - 11}" class="grid-label">{MONTH_ABBR[m]}</text>'
                            )
                            last_label_x = x
                    last_month = m
                break

        for d, cell in enumerate(col):
            if cell is None:
                continue
            y = grid_y0 + d * pitch
            fill = GRID_COLORS.get(cell["level"], GRID_COLORS[4])
            grid_rects.append(
                f'<rect x="{x}" y="{y}" width="{cell_sz}" height="{cell_sz}" rx="2.5" fill="{fill}"/>'
            )

    # Stats formatting
    total_str = f"{data['total']:,}"
    avg_str = f"{data['avg_per_day']:.2f} per day"
    week_str = f"{data['this_week']:,}"
    week_sub = fmt_week_range(data["week_start"], data["end_date"])
    best_str = f"{data['best_count']:,}"
    best_sub = fmt_md(data["best_date"])
    range_str = f"{fmt_mdy(data['start_date'])} \u2013 {fmt_mdy(data['end_date'])}"

    longest_n = data["longest_streak"]
    longest_unit = "day" if longest_n == 1 else "days"
    longest_l1, longest_l2 = fmt_streak_lines(data["longest_start"], data["longest_end"])

    curr_n = data["current_streak"]
    curr_unit = "day" if curr_n == 1 else "days"
    curr_l1, curr_l2 = fmt_streak_lines(data["current_start"], data["current_end"])

    updated_utc = fmt_mdy(data["end_date"])
    user_esc = html.escape(data["username"])

    # Legend squares aligned symmetrically between Less and More (right edge x=864)
    legend_sq = []
    sq_start_x = 757
    for idx_l in range(5):
        lx = sq_start_x + idx_l * 15
        legend_sq.append(
            f'<rect x="{lx}" y="786" width="11" height="11" rx="2.3" fill="{GRID_COLORS[idx_l]}"/>'
        )

    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="{total_str} GitHub contributions in the last year for {user_esc}">
  <defs>
    <style>
      .root {{
        font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans", Helvetica, Arial, sans-serif;
      }}
      .hdr-count {{ font-size: 16px; font-weight: 600; fill: {TEXT_PRIMARY}; }}
      .hdr-muted {{ font-size: 15.5px; font-weight: 400; fill: {TEXT_SECONDARY}; }}
      .hdr-meta {{ font-size: 12px; font-weight: 500; fill: {TEXT_MUTED}; }}
      .card-title {{ font-size: 14.5px; font-weight: 600; fill: {TEXT_PRIMARY}; }}
      .card-range {{ font-size: 12px; font-weight: 400; fill: {TEXT_MUTED}; }}
      .stat-label {{ font-size: 12.5px; font-weight: 600; fill: #c9d1d9; }}
      .stat-val {{ font-size: 26px; font-weight: 600; fill: {ACCENT_GREEN}; }}
      .stat-unit {{ font-size: 14px; font-weight: 500; fill: {ACCENT_GREEN}; }}
      .stat-sub {{ font-size: 12px; font-weight: 400; fill: {TEXT_SECONDARY}; }}
      .grid-label {{ font-size: 11.5px; font-weight: 400; fill: {TEXT_SECONDARY}; }}
      .footer-txt {{ font-size: 11.5px; font-weight: 400; fill: {TEXT_MUTED}; }}
    </style>
    <radialGradient id="isoGlow" cx="54%" cy="48%" r="48%">
      <stop offset="0%" stop-color="#39d353" stop-opacity="0.07"/>
      <stop offset="100%" stop-color="#161b22" stop-opacity="0"/>
    </radialGradient>
  </defs>

  <g class="root">
    <!-- Outer GitHub Dark Card -->
    <rect x="8" y="8" width="{width - 16}" height="{height - 16}" rx="12" fill="{BG_OUTER}" stroke="{BORDER_COLOR}" stroke-width="1.2"/>

    <!-- Subtle glow behind 3D graph -->
    <rect x="24" y="64" width="{width - 48}" height="398" rx="8" fill="url(#isoGlow)"/>

    <!-- Header -->
    <rect x="36" y="32" width="13" height="13" rx="3.2" fill="#4ec95b"/>
    <text x="58" y="43.5">
      <tspan class="hdr-count">{total_str} contributions</tspan>
      <tspan class="hdr-muted"> in the last year</tspan>
    </text>
    <text x="864" y="43" text-anchor="end" class="hdr-meta">@{user_esc} · {updated_utc}</text>

    <!-- 3D Isometric Contribution Bars -->
    <g transform="translate({tx:.2f}, {ty:.2f}) scale({scale:.4f})" shape-rendering="geometricPrecision">
      {"".join(iso_parts)}
    </g>

    <!-- Left Card: Contributions -->
    <rect x="36" y="476" width="484" height="148" rx="8" fill="{BG_PANEL}" stroke="{BORDER_COLOR}" stroke-width="1"/>
    <!-- Cube Icon -->
    <g transform="translate(54, 492)" fill="none" stroke="{ACCENT_GREEN}" stroke-width="1.35" stroke-linejoin="round">
      <polygon points="7,1 13,4.2 7,7.4 1,4.2"/>
      <polyline points="1,4.2 1,10.8 7,14 13,10.8 13,4.2"/>
      <line x1="7" y1="7.4" x2="7" y2="14"/>
    </g>
    <text x="76" y="504.5" class="card-title">Contributions</text>
    <text x="502" y="504" text-anchor="end" class="card-range">{range_str}</text>

    <!-- Contributions Columns -->
    <text x="56" y="538" class="stat-label">Total</text>
    <text x="56" y="572" class="stat-val">{total_str}</text>
    <text x="56" y="596" class="stat-sub">{avg_str}</text>

    <line x1="204" y1="528" x2="204" y2="604" stroke="{DIVIDER_COLOR}" stroke-width="1"/>

    <text x="224" y="538" class="stat-label">This week</text>
    <text x="224" y="572" class="stat-val">{week_str}</text>
    <text x="224" y="596" class="stat-sub">{week_sub}</text>

    <line x1="364" y1="528" x2="364" y2="604" stroke="{DIVIDER_COLOR}" stroke-width="1"/>

    <text x="384" y="538" class="stat-label">Best day</text>
    <text x="384" y="572" class="stat-val">{best_str}</text>
    <text x="384" y="596" class="stat-sub">{best_sub}</text>

    <!-- Right Card: Streaks -->
    <rect x="536" y="476" width="328" height="148" rx="8" fill="{BG_PANEL}" stroke="{BORDER_COLOR}" stroke-width="1"/>
    <!-- Flame Icon -->
    <g transform="translate(554, 492)" fill="none" stroke="{ACCENT_GREEN}" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round">
      <path d="M7.2,1.2 C7.2,1.2 11.4,4.8 11.4,8.6 C11.4,11.4 9.3,13.6 6.6,13.6 C3.9,13.6 1.8,11.4 1.8,8.6 C1.8,6.7 2.8,5.1 4.1,4.0 C4.0,5.5 4.8,6.3 5.5,6.4 C5.2,4.4 6.0,2.5 7.2,1.2 Z"/>
    </g>
    <text x="576" y="504.5" class="card-title">Streaks</text>

    <!-- Streaks Columns -->
    <text x="556" y="538" class="stat-label">Longest</text>
    <text x="556" y="572"><tspan class="stat-val">{longest_n}</tspan><tspan class="stat-unit"> {longest_unit}</tspan></text>
    <text x="556" y="594" class="stat-sub">{longest_l1}</text>
    <text x="556" y="610" class="stat-sub">{longest_l2}</text>

    <line x1="700" y1="528" x2="700" y2="608" stroke="{DIVIDER_COLOR}" stroke-width="1"/>

    <text x="720" y="538" class="stat-label">Current</text>
    <text x="720" y="572"><tspan class="stat-val">{curr_n}</tspan><tspan class="stat-unit"> {curr_unit}</tspan></text>
    <text x="720" y="594" class="stat-sub">{curr_l1}</text>
    <text x="720" y="610" class="stat-sub">{curr_l2}</text>

    <!-- Bottom 2D Contribution Heatmap -->
    {"".join(month_labels)}
    <text x="36" y="{grid_y0 + 1 * pitch + 9.5}" class="grid-label">Mon</text>
    <text x="36" y="{grid_y0 + 3 * pitch + 9.5}" class="grid-label">Wed</text>
    <text x="36" y="{grid_y0 + 5 * pitch + 9.5}" class="grid-label">Fri</text>
    {"".join(grid_rects)}

    <!-- Footer & Legend -->
    <text x="72" y="796" class="footer-txt">Auto-updated via GitHub Actions</text>
    <text x="749" y="796" text-anchor="end" class="footer-txt">Less</text>
    {"".join(legend_sq)}
    <text x="864" y="796" text-anchor="end" class="footer-txt">More</text>
  </g>
</svg>
'''
    return svg


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate isometric 3D GitHub contributions SVG.")
    parser.add_argument("--username", default=os.environ.get("GH_USERNAME", "gvbytes"))
    parser.add_argument("--output", default="assets/contributions-3d.svg")
    args = parser.parse_args()

    data = collect_data(args.username)
    svg = render_svg(data)

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(svg, encoding="utf-8")
    print(
        f"Generated {out_path} for @{data['username']}: "
        f"{data['total']} contributions, best={data['best_count']}, "
        f"longest={data['longest_streak']}d, current={data['current_streak']}d"
    )


if __name__ == "__main__":
    main()
