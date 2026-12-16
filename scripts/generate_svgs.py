#!/usr/bin/env python3
"""
Generate animated dark-crimson terminal SVGs for IlhamInsight's GitHub Profile README.

Usage:
  # Local generation from cached snapshot (instant, offline-safe):
  python scripts/generate_svgs.py --snapshot

  # Local generation from scratch cache directory (recomputes avatar matrix too):
  python scripts/generate_svgs.py --cache-dir <dir>

  # Live generation (used by GitHub Actions daily workflow; uses GraphQL with GITHUB_TOKEN
  # and safely falls back to scripts/github_snapshot.json if unauthenticated REST hits rate limit):
  python scripts/generate_svgs.py --live
"""

import argparse
import html as html_mod
import json
import math
import os
import re
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

USERNAME = "IlhamInsight"
REPO_ROOT = Path(__file__).resolve().parent.parent
ASSETS_DIR = REPO_ROOT / "assets"
AVATAR_MATRIX_PATH = REPO_ROOT / "scripts" / "avatar_matrix.json"
SNAPSHOT_PATH = REPO_ROOT / "scripts" / "github_snapshot.json"
CONTRIB_CACHE_PATH = REPO_ROOT / "scripts" / "contributions_snapshot.json"

# Only true programming & web markup/style languages (exclude Docker, Jupyter JSON, Java, Hack, Shell)
EXCLUDED_LANGUAGES = {
    "_error",
    "Dockerfile",
    "Jupyter Notebook",
    "Java",
    "Hack",
    "Shell",
    "PowerShell",
    "Batchfile",
    "Makefile",
    "Procfile",
}

# ---------------------------------------------------------------------------
# 5x7 / 7x7 LED pixel font for "ILHAM"
# ---------------------------------------------------------------------------
PIXEL_FONT = {
    "I": [
        "11111",
        "00100",
        "00100",
        "00100",
        "00100",
        "00100",
        "11111",
    ],
    "L": [
        "10000",
        "10000",
        "10000",
        "10000",
        "10000",
        "10000",
        "11111",
    ],
    "H": [
        "10001",
        "10001",
        "10001",
        "11111",
        "10001",
        "10001",
        "10001",
    ],
    "A": [
        "01110",
        "10001",
        "10001",
        "11111",
        "10001",
        "10001",
        "10001",
    ],
    "M": [
        "1000001",
        "1100011",
        "1010101",
        "1001001",
        "1000001",
        "1000001",
        "1000001",
    ],
}


# ---------------------------------------------------------------------------
# Fetch live GitHub data (GraphQL with token = 1 API call; safe REST fallback)
# ---------------------------------------------------------------------------
def fetch_live_graphql(token):
    query = """
    query($login: String!) {
      user(login: $login) {
        login
        name
        followers { totalCount }
        repositories(first: 100, ownerAffiliations: OWNER, isFork: false, privacy: PUBLIC) {
          totalCount
          nodes {
            name
            stargazerCount
            languages(first: 10, orderBy: {field: SIZE, direction: DESC}) {
              edges {
                size
                node { name }
              }
            }
          }
        }
        allPublicRepos: repositories(first: 1, ownerAffiliations: OWNER, privacy: PUBLIC) {
          totalCount
        }
        pullRequests(first: 1) { totalCount }
        issues(first: 1) { totalCount }
        contributionsCollection {
          totalCommitContributions
          restrictedContributionsCount
          contributionCalendar {
            totalContributions
            weeks {
              contributionDays {
                date
                contributionCount
                contributionLevel
              }
            }
          }
        }
      }
    }
    """
    payload = json.dumps({"query": query, "variables": {"login": USERNAME}}).encode("utf-8")
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "IlhamInsight-Profile-Generator/2.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        raw = json.loads(resp.read().decode("utf-8"))
    if "errors" in raw:
        raise RuntimeError(f"GraphQL errors: {raw['errors']}")

    u = raw["data"]["user"]
    repo_nodes = u["repositories"]["nodes"]
    repos = []
    repo_langs = {}
    for node in repo_nodes:
        repos.append({
            "name": node["name"],
            "fork": False,
            "stargazers_count": node["stargazerCount"],
        })
        ldict = {}
        for edge in node["languages"]["edges"]:
            ldict[edge["node"]["name"]] = edge["size"]
        repo_langs[node["name"]] = ldict

    data = {
        "user": {
            "login": u["login"],
            "name": u["name"],
            "public_repos": u["allPublicRepos"]["totalCount"],
            "followers": u["followers"]["totalCount"],
        },
        "repos": repos,
        "repo_languages": repo_langs,
        "prs_count": u["pullRequests"]["totalCount"],
        "issues_count": u["issues"]["totalCount"],
        "commits_count": u["contributionsCollection"]["totalCommitContributions"],
    }

    lvl_map = {
        "NONE": 0,
        "FIRST_QUARTILE": 1,
        "SECOND_QUARTILE": 2,
        "THIRD_QUARTILE": 3,
        "FOURTH_QUARTILE": 4,
    }
    days = []
    cal = u["contributionsCollection"]["contributionCalendar"]
    for wk in cal["weeks"]:
        for d in wk["contributionDays"]:
            days.append((d["date"], lvl_map.get(d["contributionLevel"], 0), d["contributionCount"]))

    return data, build_contrib_info(days, cal["totalContributions"])


def fetch_live_rest(token=None):
    snapshot = load_snapshot()
    headers = {
        "User-Agent": "IlhamInsight-Profile-Generator/2.0",
        "Accept": "application/vnd.github+json",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    def get_text(url, accept=None):
        h = dict(headers)
        if accept:
            h["Accept"] = accept
            h.pop("Authorization", None)
        req = urllib.request.Request(url, headers=h)
        with urllib.request.urlopen(req, timeout=25) as r:
            return r.read().decode("utf-8", errors="replace")

    def get_json(url):
        return json.loads(get_text(url))

    rate_limited = False
    try:
        user = get_json(f"https://api.github.com/users/{USERNAME}")
        repos = get_json(f"https://api.github.com/users/{USERNAME}/repos?per_page=100&sort=updated")
    except urllib.error.HTTPError as e:
        if e.code == 403 and snapshot:
            print("[WARN] GitHub REST API rate-limited (403). Using verified local snapshot for repo & language stats.")
            contrib_html = get_text(f"https://github.com/users/{USERNAME}/contributions", accept="text/html")
            return snapshot, parse_contributions(contrib_html), False
        raise

    owned_repos = [r for r in repos if not r.get("fork")]
    repo_langs = dict(snapshot.get("repo_languages", {})) if snapshot else {}
    fetched_ok = 0
    for r in owned_repos:
        try:
            langs = get_json(r["languages_url"])
            repo_langs[r["name"]] = langs
            fetched_ok += 1
        except urllib.error.HTTPError as e:
            if e.code == 403:
                rate_limited = True
                break
        except Exception:
            pass

    if rate_limited:
        print(
            f"[WARN] GitHub REST API rate-limited after {fetched_ok}/{len(owned_repos)} repos. "
            "Preserving full language stats from scripts/github_snapshot.json."
        )

    data = {
        "user": {
            "login": user.get("login", USERNAME),
            "name": user.get("name"),
            "public_repos": user.get("public_repos", len(repos)),
            "followers": user.get("followers", 0),
        },
        "repos": [
            {
                "name": r["name"],
                "fork": r.get("fork", False),
                "stargazers_count": r.get("stargazers_count", 0),
            }
            for r in repos
        ],
        "repo_languages": repo_langs,
    }

    for key, url in [
        ("prs_count", f"https://api.github.com/search/issues?q=author:{USERNAME}+type:pr&per_page=1"),
        ("issues_count", f"https://api.github.com/search/issues?q=author:{USERNAME}+type:issue&per_page=1"),
        ("commits_count", f"https://api.github.com/search/commits?q=author:{USERNAME}&per_page=1"),
    ]:
        try:
            data[key] = get_json(url).get("total_count", 0)
        except Exception:
            data[key] = snapshot.get(key, 0) if snapshot else 0

    contrib_html = get_text(f"https://github.com/users/{USERNAME}/contributions", accept="text/html")
    return data, parse_contributions(contrib_html), (not rate_limited)


def load_snapshot():
    if SNAPSHOT_PATH.exists():
        return json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
    return None


def save_snapshot(data):
    SNAPSHOT_PATH.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


# ---------------------------------------------------------------------------
# Contributions parsing & streak computation
# ---------------------------------------------------------------------------
def build_contrib_info(days, total_override=None):
    days = sorted(days, key=lambda x: x[0])
    total = total_override if (total_override is not None and total_override > 0) else sum(c for _, _, c in days)

    longest = 0
    longest_dates = set()
    longest_range = (None, None)
    cur = 0
    cur_list = []
    for d, lvl, cnt in days:
        if cnt > 0 or lvl > 0:
            cur += 1
            cur_list.append(d)
            if cur > longest:
                longest = cur
                longest_dates = set(cur_list)
                longest_range = (cur_list[0], cur_list[-1])
        else:
            cur = 0
            cur_list = []

    curr_streak = 0
    curr_dates = set()
    curr_range = (None, None)
    idx = len(days) - 1
    if idx >= 0 and days[idx][2] == 0 and days[idx][1] == 0:
        idx -= 1
    cur_back = []
    while idx >= 0 and (days[idx][2] > 0 or days[idx][1] > 0):
        cur_back.append(days[idx][0])
        curr_streak += 1
        idx -= 1
    if cur_back:
        curr_dates = set(cur_back)
        curr_range = (cur_back[-1], cur_back[0])

    return {
        "days": days,
        "total": total,
        "current_streak": curr_streak,
        "current_range": curr_range,
        "current_dates": curr_dates,
        "longest_streak": longest,
        "longest_range": longest_range,
        "longest_dates": longest_dates,
    }


def parse_contributions(contrib_html):
    cells = re.findall(r'data-date="(\d{4}-\d{2}-\d{2})"[^>]*data-level="(\d)"', contrib_html)
    if not cells:
        rev = re.findall(r'data-level="(\d)"[^>]*data-date="(\d{4}-\d{2}-\d{2})"', contrib_html)
        cells = [(d, l) for l, d in rev]

    id_to_date = dict(re.findall(r'id="(contribution-day-component-[^"]+)"[^>]*data-date="(\d{4}-\d{2}-\d{2})"', contrib_html))
    if not id_to_date:
        id_to_date = {i: d for d, i in re.findall(r'data-date="(\d{4}-\d{2}-\d{2})"[^>]*id="(contribution-day-component-[^"]+)"', contrib_html)}

    tooltips = re.findall(r'for="(contribution-day-component-[^"]+)"[^>]*>([^<]+)<', contrib_html)
    date_counts = {}
    for tid, txt in tooltips:
        dt = id_to_date.get(tid)
        if not dt:
            continue
        m = re.match(r"(\d+)\s+contribution", txt.strip())
        date_counts[dt] = int(m.group(1)) if m else 0

    dedup = {d: int(lvl) for d, lvl in cells}
    days = [(d, dedup[d], date_counts.get(d, 0)) for d in sorted(dedup.keys())]

    total_hdr = None
    m_tot = re.search(r"([\d,]+)\s+contributions\s+in\s+the\s+last\s+year", contrib_html, re.I)
    if m_tot:
        total_hdr = int(m_tot.group(1).replace(",", ""))
    return build_contrib_info(days, total_hdr)


def save_contrib_snapshot(contrib_info):
    payload = {
        "total": contrib_info["total"],
        "days": contrib_info["days"],
    }
    CONTRIB_CACHE_PATH.write_text(json.dumps(payload), encoding="utf-8")


def load_contrib_snapshot():
    raw = json.loads(CONTRIB_CACHE_PATH.read_text(encoding="utf-8"))
    days = [tuple(x) for x in raw["days"]]
    return build_contrib_info(days, raw.get("total"))


def fmt_short_date(iso_str):
    if not iso_str:
        return ""
    dt = datetime.strptime(iso_str, "%Y-%m-%d")
    return dt.strftime("%b %d").replace(" 0", " ")


# ---------------------------------------------------------------------------
# Compute 34x34 dot-matrix portrait from avatar image
# ---------------------------------------------------------------------------
def build_avatar_matrix(avatar_path=None, size=34):
    if avatar_path and Path(avatar_path).exists():
        try:
            from PIL import Image, ImageEnhance, ImageFilter
            img = Image.open(avatar_path).convert("RGB")
            w, h = img.size
            cropped = img.crop((int(w * 0.16), int(h * 0.01), int(w * 0.84), int(h * 0.74)))
            cropped = cropped.filter(ImageFilter.UnsharpMask(radius=2, percent=165, threshold=3))
            cropped = ImageEnhance.Contrast(cropped).enhance(1.32)
            small = cropped.resize((size, size), Image.Resampling.LANCZOS)

            matrix = []
            cx = (size - 1) / 2.0
            cy = size * 0.49
            for y in range(size):
                row = []
                for x in range(size):
                    r, g, b = small.getpixel((x, y))
                    nx = (x - cx) / (size * 0.5)
                    ny = (y - cy) / (size * 0.5)

                    if ny < 0.28:
                        ell = (nx / 0.74) ** 2 + ((ny + 0.08) / 0.85) ** 2
                    else:
                        ell = (nx / 0.90) ** 2 + ((ny - 0.18) / 0.86) ** 2
                    if ell > 1.02:
                        row.append(0)
                        continue

                    mx, mn = max(r, g, b), min(r, g, b)
                    sat = (mx - mn) / (mx + 1.0)
                    lum = (0.35 * r + 0.45 * g + 0.20 * b) / 255.0

                    core_face = (nx / 0.42) ** 2 + ((ny - 0.06) / 0.46) ** 2
                    is_moon = (ny < 0.06 and core_face > 1.0 and lum > 0.60 and sat < 0.28)
                    is_outer_wave = (ell > 0.58 and lum > 0.50 and sat < 0.30)
                    if is_moon or is_outer_wave:
                        row.append(0)
                        continue

                    red_boost = max(0.0, (r - b) / 255.0)
                    val = lum * 0.76 + red_boost * 0.44
                    if core_face < 0.85:
                        val += 0.10 * (1.0 - core_face / 0.85)
                    elif ny > 0.32 and abs(nx) > 0.30:
                        val *= 0.74

                    if ell < 0.76:
                        val = max(val, 0.19)
                    else:
                        val *= max(0.0, 1.0 - (ell - 0.76) / 0.26)

                    if val < 0.12:
                        lvl = 0
                    elif val < 0.25:
                        lvl = 1
                    elif val < 0.39:
                        lvl = 2
                    elif val < 0.55:
                        lvl = 3
                    elif val < 0.71:
                        lvl = 4
                    else:
                        lvl = 5
                    row.append(lvl)
                matrix.append(row)

            AVATAR_MATRIX_PATH.parent.mkdir(parents=True, exist_ok=True)
            AVATAR_MATRIX_PATH.write_text(json.dumps(matrix), encoding="utf-8")
            return matrix
        except Exception as e:
            print("Avatar matrix generation skipped:", e)

    if AVATAR_MATRIX_PATH.exists():
        return json.loads(AVATAR_MATRIX_PATH.read_text(encoding="utf-8"))
    return [[0] * size for _ in range(size)]


# ---------------------------------------------------------------------------
# 1. ANIMATED HERO SVG (880 x 262)
#    - Scanning cyber beam over 34x34 dot-matrix portrait
#    - Floating + neon wave LED "ILHAM" wordmark with soft crimson glow
#    - Live 3-line typing terminal animation (type -> pause -> erase -> next)
#    - Sweeping top laser border
# ---------------------------------------------------------------------------
def generate_hero_svg(data, avatar_matrix):
    public_repos = data["user"].get("public_repos", 28)

    palette = {
        0: None,
        1: "#380d12",
        2: "#6b141a",
        3: "#a81d22",
        4: "#e02a2a",
        5: "#ff564c",
    }

    portrait_rects = []
    n_grid = len(avatar_matrix) or 34
    cell = 204.0 / n_grid
    dot = round(cell * 0.78, 2)
    ox, oy = 28.0, 28.0
    for r_idx, row in enumerate(avatar_matrix):
        for c_idx, lvl in enumerate(row):
            if lvl == 0:
                continue
            x = ox + c_idx * cell
            y = oy + r_idx * cell
            if lvl == 5:
                delay = ((r_idx * 3 + c_idx) % 10) * 0.28
                portrait_rects.append(
                    f'<rect x="{x:.1f}" y="{y:.1f}" width="{dot}" height="{dot}" rx="1.1" '
                    f'fill="{palette[lvl]}" class="px-spark" style="animation-delay:{delay:.2f}s" />'
                )
            else:
                portrait_rects.append(
                    f'<rect x="{x:.1f}" y="{y:.1f}" width="{dot}" height="{dot}" rx="1.1" fill="{palette[lvl]}" />'
                )

    # Animated LED Pixel-Block Wordmark "ILHAM"
    # Each letter is grouped so it bobs smoothly in a harmonic wave,
    # while individual lit LEDs ripple left-to-right with a bright neon flare!
    word = "ILHAM"
    wx_start = 286.0
    wy_start = 36.0
    step = 15.2
    sq = 12.2
    row_colors = ["#ff4b45", "#f63732", "#e82b27", "#dc2626", "#c81e22", "#b3191d", "#9a151a"]

    letter_groups = []
    glow_rects = []
    cur_col = 0
    for l_idx, ch in enumerate(word):
        glyph = PIXEL_FONT[ch]
        w_cols = len(glyph[0])
        g_rects = []
        for ry, line in enumerate(glyph):
            for rx, bit in enumerate(line):
                x = wx_start + (cur_col + rx) * step
                y = wy_start + ry * step
                if bit == "1":
                    col = row_colors[ry]
                    wave_delay = (cur_col + rx) * 0.08 + ry * 0.04
                    g_rects.append(
                        f'<rect x="{x:.1f}" y="{y:.1f}" width="{sq}" height="{sq}" rx="2.6" '
                        f'fill="{col}" class="led-lit" style="animation-delay:{wave_delay:.2f}s" />'
                    )
                    glow_rects.append(
                        f'<rect x="{x:.1f}" y="{y:.1f}" width="{sq}" height="{sq}" rx="2.6" fill="#ff3b30" />'
                    )
                else:
                    g_rects.append(
                        f'<rect x="{x:.1f}" y="{y:.1f}" width="{sq}" height="{sq}" rx="2.6" fill="#141117" />'
                    )
        float_delay = l_idx * 0.24
        letter_groups.append(
            f'<g class="letter-float" style="animation-delay:{float_delay:.2f}s">{"".join(g_rects)}</g>'
        )
        cur_col += w_cols + 1

    cursor_x = wx_start + cur_col * step
    cursor_y = wy_start + 6 * step

    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="880" height="262" viewBox="0 0 880 262" fill="none">
  <defs>
    <radialGradient id="heroGlow" cx="68%" cy="32%" r="58%">
      <stop offset="0%" stop-color="#ef4444" stop-opacity="0.18" />
      <stop offset="55%" stop-color="#7f1d1d" stop-opacity="0.06" />
      <stop offset="100%" stop-color="#0b0b0f" stop-opacity="0" />
    </radialGradient>
    <radialGradient id="avatarGlow" cx="50%" cy="50%" r="50%">
      <stop offset="0%" stop-color="#ef4444" stop-opacity="0.18" />
      <stop offset="100%" stop-color="#0b0b0f" stop-opacity="0" />
    </radialGradient>
    <linearGradient id="scanBeam" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#ff4b45" stop-opacity="0" />
      <stop offset="50%" stop-color="#ff4b45" stop-opacity="0.34" />
      <stop offset="100%" stop-color="#ff4b45" stop-opacity="0" />
    </linearGradient>
    <linearGradient id="topLaser" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0%" stop-color="#ef4444" stop-opacity="0" />
      <stop offset="50%" stop-color="#ff5c57" stop-opacity="0.95" />
      <stop offset="100%" stop-color="#ef4444" stop-opacity="0" />
    </linearGradient>
    <filter id="neonBlur" x="-15%" y="-15%" width="130%" height="130%">
      <feGaussianBlur stdDeviation="5.5" />
    </filter>
    <clipPath id="portraitClip">
      <rect x="24" y="24" width="212" height="212" rx="12" />
    </clipPath>
    <clipPath id="cardClip">
      <rect x="1" y="1" width="878" height="260" rx="14" />
    </clipPath>
    <clipPath id="typeClip">
      <rect x="308" y="184" width="0" height="24">
        <animate attributeName="width" values="0;316;316;0;0" keyTimes="0;0.42;0.82;0.96;1" dur="4s" repeatCount="indefinite" />
      </rect>
    </clipPath>
    <style>
      .mono {{ font-family: 'JetBrains Mono', 'Fira Code', 'SFMono-Regular', Consolas, 'Liberation Mono', Menlo, monospace; }}
      .sans {{ font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif; }}

      .letter-float {{
        animation: letterWave 3.2s ease-in-out infinite;
      }}
      .led-lit {{
        animation: ledShimmer 3.0s ease-in-out infinite;
      }}
      .neon-halo {{
        animation: haloPulse 3.2s ease-in-out infinite;
      }}
      .px-spark {{
        animation: sparkPulse 2.8s ease-in-out infinite;
      }}
      .scanline {{
        animation: portraitScan 4.2s ease-in-out infinite;
      }}
      .laser-bar {{
        animation: laserSweep 4.8s linear infinite;
      }}
      .cursor {{
        animation: blink 1.05s steps(2, start) infinite;
      }}
      .status-dot {{
        animation: statusPulse 2.2s ease-in-out infinite;
      }}

      /* Live 3-line terminal typing ticker (12s total cycle = 4s per line) */
      .term-line-1 {{ opacity: 1; animation: showLine1 12s linear infinite; }}
      .term-line-2 {{ opacity: 0; animation: showLine2 12s linear infinite; }}
      .term-line-3 {{ opacity: 0; animation: showLine3 12s linear infinite; }}

      @keyframes letterWave {{
        0%, 100% {{ transform: translateY(0px); }}
        50% {{ transform: translateY(-4px); }}
      }}
      @keyframes ledShimmer {{
        0%, 100% {{ opacity: 0.86; filter: brightness(1); }}
        25% {{ opacity: 1; fill: #ff7a72; }}
        50% {{ opacity: 0.92; }}
      }}
      @keyframes haloPulse {{
        0%, 100% {{ opacity: 0.22; }}
        50% {{ opacity: 0.44; }}
      }}
      @keyframes sparkPulse {{
        0%, 100% {{ opacity: 1; }}
        50% {{ opacity: 0.45; }}
      }}
      @keyframes portraitScan {{
        0% {{ transform: translateY(-32px); opacity: 0; }}
        12% {{ opacity: 1; }}
        88% {{ opacity: 1; }}
        100% {{ transform: translateY(224px); opacity: 0; }}
      }}
      @keyframes laserSweep {{
        0% {{ transform: translateX(-260px); }}
        100% {{ transform: translateX(920px); }}
      }}
      @keyframes blink {{
        0%, 49% {{ opacity: 1; }}
        50%, 100% {{ opacity: 0.1; }}
      }}
      @keyframes statusPulse {{
        0%, 100% {{ opacity: 1; }}
        50% {{ opacity: 0.3; }}
      }}

      @keyframes showLine1 {{
        0%, 32.5% {{ opacity: 1; }}
        33.3%, 100% {{ opacity: 0; }}
      }}
      @keyframes showLine2 {{
        0%, 33.2% {{ opacity: 0; }}
        33.4%, 65.8% {{ opacity: 1; }}
        66.6%, 100% {{ opacity: 0; }}
      }}
      @keyframes showLine3 {{
        0%, 66.5% {{ opacity: 0; }}
        66.7%, 99.2% {{ opacity: 1; }}
        100% {{ opacity: 0; }}
      }}
    </style>
  </defs>

  <rect x="1" y="1" width="878" height="260" rx="14" fill="#0b0b0f" stroke="#22222b" stroke-width="1.2" />
  <rect x="1" y="1" width="878" height="260" rx="14" fill="url(#heroGlow)" />

  <!-- Sweeping neon top border laser -->
  <g clip-path="url(#cardClip)">
    <rect x="0" y="1" width="240" height="2.4" fill="url(#topLaser)" class="laser-bar" />
  </g>

  <circle cx="134" cy="131" r="108" fill="url(#avatarGlow)" />
  <line x1="258" y1="28" x2="258" y2="234" stroke="#1b1b24" stroke-width="1" />

  <!-- Dot-matrix portrait + animated cyber scanline -->
  <g clip-path="url(#portraitClip)">
    <g id="avatar-matrix">{"".join(portrait_rects)}</g>
    <rect x="24" y="24" width="212" height="24" fill="url(#scanBeam)" class="scanline" />
  </g>

  <!-- Soft neon glow halo behind ILHAM -->
  <g filter="url(#neonBlur)" class="neon-halo">
    {"".join(glow_rects)}
  </g>

  <!-- Floating + shimmering LED Pixel-Block Wordmark: ILHAM -->
  <g id="wordmark">
    {"".join(letter_groups)}
    <rect x="{cursor_x:.1f}" y="{cursor_y:.1f}" width="{sq}" height="{sq}" rx="2.6" fill="#ff564c" class="cursor" />
  </g>

  <!-- Primary Role Title -->
  <text x="286" y="174" class="sans" fill="#f4f4f5" font-size="16" font-weight="600" letter-spacing="0.2">
    Backend Developer &amp; Home Server Administrator
  </text>

  <!-- Live Animated Typing Terminal Line (3 rotating factual messages, seamless transparent clip) -->
  <g>
    <text x="286" y="201" class="mono" fill="#ef4444" font-size="12.5" font-weight="700">$&gt;</text>
    <g clip-path="url(#typeClip)">
      <g class="term-line-1">
        <text x="308" y="201" class="mono" fill="#e4e4e7" font-size="12.2">Building Python &amp; PHP backend systems</text>
      </g>
      <g class="term-line-2">
        <text x="308" y="201" class="mono" fill="#e4e4e7" font-size="12.2">Deploying Dockerized ML &amp; search engines</text>
      </g>
      <g class="term-line-3">
        <text x="308" y="201" class="mono" fill="#e4e4e7" font-size="12.2">Managing Ubuntu home servers &amp; Nginx ops</text>
      </g>
    </g>
    <!-- Synchronized gliding crimson block caret -->
    <rect x="308" y="190" width="7" height="14" rx="1.5" fill="#ff4b45" class="cursor">
      <animate attributeName="x" values="308;624;624;308;308" keyTimes="0;0.42;0.82;0.96;1" dur="4s" repeatCount="indefinite" />
    </rect>
  </g>

  <!-- Bottom Meta Bar -->
  <rect x="286" y="222" width="8" height="8" rx="1.8" fill="#ef4444" class="status-dot" />
  <text x="302" y="230" class="mono" font-size="11.5"><tspan fill="#d4d4d8">Muhammad Ilham</tspan><tspan fill="#52525b">  ·  </tspan><tspan fill="#a1a1aa">@IlhamInsight</tspan><tspan fill="#52525b">  ·  </tspan><tspan fill="#a1a1aa">{public_repos} public repos</tspan><tspan fill="#52525b">  ·  </tspan><tspan fill="#a1a1aa">Indonesia</tspan></text>
</svg>
'''
    (ASSETS_DIR / "hero.svg").write_text(svg, encoding="utf-8")


# ---------------------------------------------------------------------------
# 2. ANIMATED ABOUT GIT LOG --GRAPH SVG (880 x 284)
#    - Live glowing commit signal packet travelling upward along git rail
#    - Expanding sonar ring on HEAD -> main
#    - Subtle live row highlight sweep
# ---------------------------------------------------------------------------
def generate_about_svg():
    entries = [
        ("b09c3fe", True, "deployed CRISP-DM audio, image & land-cover ML services on Docker", "Dec 2026"),
        ("984cf24", False, "built Yuris Hybrid Search (BM25 + LSA 128D) with Laravel & Python", "Dec 2026"),
        ("f357169", False, "dockerized RPC room-booking stack behind Nginx reverse proxy", "Oct 2026"),
        ("c3eb546", False, "shipped Sentinel-2 East Java land-cover classification web app", "Oct 2026"),
        ("4a677e8", False, "configured production-ready full-stack Django deployments", "May 2026"),
        ("82583cc", False, "init: backend PHP/PDO web systems & Ubuntu home server maintenance", "2024-25"),
    ]

    rows = []
    start_y = 82
    gap_y = 34
    end_y = start_y + (len(entries) - 1) * gap_y

    for i, (sha, is_head, msg, dt) in enumerate(entries):
        y = start_y + i * gap_y
        msg_esc = html_mod.escape(msg)
        row_delay = i * 0.45
        if is_head:
            node = (
                f'<circle cx="42" cy="{y - 4}" r="6" fill="none" stroke="#ff4b45" stroke-width="1.5" class="sonar" />'
                f'<circle cx="42" cy="{y - 4}" r="6.2" fill="#0b0b0f" stroke="#ff453a" stroke-width="2" />'
                f'<circle cx="42" cy="{y - 4}" r="2.8" fill="#ff5c57" />'
            )
            line_text = (
                f'<text x="64" y="{y}" class="mono row-glow" style="animation-delay:{row_delay:.2f}s" font-size="12.5">'
                f'<tspan fill="#ef4444" font-weight="600">{sha}</tspan>'
                f'<tspan fill="#ff5c57" font-weight="600"> (HEAD -&gt; main)</tspan>'
                f'<tspan fill="#f4f4f5"> {msg_esc}</tspan>'
                f'</text>'
            )
        else:
            node = (
                f'<circle cx="42" cy="{y - 4}" r="4.2" fill="#dc2626" stroke="#0b0b0f" stroke-width="1.6" '
                f'class="node-pulse" style="animation-delay:{(len(entries)-1-i)*0.55:.2f}s" />'
            )
            line_text = (
                f'<text x="64" y="{y}" class="mono row-glow" style="animation-delay:{row_delay:.2f}s" font-size="12.5">'
                f'<tspan fill="#b91c1c" font-weight="600">{sha}</tspan>'
                f'<tspan fill="#d4d4d8"> {msg_esc}</tspan>'
                f'</text>'
            )

        date_text = (
            f'<text x="852" y="{y}" text-anchor="end" class="mono" fill="#6b7280" font-size="11.5">{dt}</text>'
        )
        rows.append(node + line_text + date_text)

    travel = end_y - start_y
    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="880" height="284" viewBox="0 0 880 284" fill="none">
  <defs>
    <filter id="dotGlow" x="-60%" y="-60%" width="220%" height="220%">
      <feGaussianBlur stdDeviation="2.5" result="b" />
      <feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>
    </filter>
    <style>
      .mono {{ font-family: 'JetBrains Mono', 'Fira Code', 'SFMono-Regular', Consolas, 'Liberation Mono', Menlo, monospace; }}
      .sonar {{
        transform-box: fill-box;
        transform-origin: center;
        animation: sonarRing 2.6s ease-out infinite;
      }}
      .packet {{
        animation: railClimb 3.4s ease-in-out infinite;
      }}
      .node-pulse {{
        animation: nodeLit 3.4s ease-in-out infinite;
      }}
      .row-glow {{
        animation: rowFade 5.4s ease-in-out infinite;
      }}
      @keyframes sonarRing {{
        0% {{ transform: scale(1); opacity: 0.85; }}
        100% {{ transform: scale(2.4); opacity: 0; }}
      }}
      @keyframes railClimb {{
        0% {{ transform: translateY(0px); opacity: 0; }}
        12% {{ opacity: 1; }}
        88% {{ opacity: 1; }}
        100% {{ transform: translateY(-{travel}px); opacity: 0; }}
      }}
      @keyframes nodeLit {{
        0%, 100% {{ fill: #b91c1c; }}
        30% {{ fill: #ff5c57; }}
      }}
      @keyframes rowFade {{
        0%, 100% {{ opacity: 0.86; }}
        25% {{ opacity: 1; }}
      }}
    </style>
  </defs>

  <rect x="1" y="1" width="878" height="282" rx="14" fill="#0b0b0f" stroke="#22222b" stroke-width="1.2" />

  <rect x="24" y="21" width="10" height="10" rx="2" fill="#ef4444" />
  <text x="42" y="30" class="mono" fill="#f4f4f5" font-size="13.5" font-weight="700">about</text>
  <text x="96" y="30" class="mono" fill="#6b7280" font-size="12">git log --graph --oneline</text>
  <text x="854" y="30" text-anchor="end" class="mono" fill="#52525b" font-size="11.5">verified commits</text>
  <line x1="24" y1="48" x2="856" y2="48" stroke="#1b1b24" stroke-width="1" />

  <!-- Vertical Git Rail + Live Climbing Data Packet -->
  <line x1="42" y1="{start_y - 4}" x2="42" y2="{end_y - 4}" stroke="#7f1d1d" stroke-width="2" />
  <circle cx="42" cy="{end_y - 4}" r="3.4" fill="#ff7a72" filter="url(#dotGlow)" class="packet" />

  {"".join(rows)}
</svg>
'''
    (ASSETS_DIR / "about-gitlog.svg").write_text(svg, encoding="utf-8")


# ---------------------------------------------------------------------------
# 3. ANIMATED STACK SVG (880 x 192)
#    - Cascading floating wave across all 10 tech cards
#    - Brand top-accent flare in sync with wave
#    - Blinking terminal cursor on command header
# ---------------------------------------------------------------------------
def generate_stack_svg():
    items = [
        ("Python", "#FFD43B",
         '<g transform="translate(0,0) scale(1.16)">'
         '<path fill="#3776AB" d="M11.9 1.5c-4.5 0-4.2 1.9-4.2 1.9v2h4.3v.6H6.1S3 5.6 3 10.3s2.7 4.5 2.7 4.5h1.6v-2.2s-.1-2.7 2.6-2.7h4.5s2.5 0 2.5-2.4V3.9S17.3 1.5 11.9 1.5zM9.4 2.9a.9.9 0 1 1 0 1.8.9.9 0 0 1 0-1.8z"/>'
         '<path fill="#FFD43B" d="M12.1 22.5c4.5 0 4.2-1.9 4.2-1.9v-2H12v-.6h5.9s3.1.4 3.1-4.3-2.7-4.5-2.7-4.5h-1.6v2.2s.1 2.7-2.6 2.7H9.6s-2.5 0-2.5 2.4v3.6s-.4 2.4 5 2.4zm2.5-1.4a.9.9 0 1 1 0-1.8.9.9 0 0 1 0 1.8z"/>'
         '</g>'),
        ("PHP", "#777BB4",
         '<g transform="translate(0,2)">'
         '<ellipse cx="14" cy="12" rx="14" ry="8.5" fill="#777BB4" />'
         '<text x="14" y="15.2" text-anchor="middle" fill="#ffffff" font-family="sans-serif" font-size="9.5" font-weight="800" font-style="italic">php</text>'
         '</g>'),
        ("Laravel", "#FF2D20",
         '<g transform="translate(2,1) scale(1.0)">'
         '<path fill="none" stroke="#FF2D20" stroke-width="1.8" stroke-linejoin="round" d="M2 7l5-3 5 3v7l5-3 5 3v5l-10 6-10-6V7z"/>'
         '<path fill="none" stroke="#FF2D20" stroke-width="1.5" stroke-linejoin="round" d="M2 7l5 3 5-3M7 10v11M12 14l5 3 5-3M17 17v5"/>'
         '</g>'),
        ("Django", "#44B78B",
         '<g transform="translate(1,1)">'
         '<rect x="1" y="1" width="24" height="24" rx="5" fill="#092E20" stroke="#44B78B" stroke-width="1.2" />'
         '<text x="13" y="17.5" text-anchor="middle" fill="#44B78B" font-family="sans-serif" font-size="13" font-weight="800">dj</text>'
         '</g>'),
        ("JavaScript", "#F7DF1E",
         '<g transform="translate(1,1)">'
         '<rect x="1" y="1" width="24" height="24" rx="4" fill="#F7DF1E" />'
         '<text x="16" y="20.5" text-anchor="middle" fill="#111111" font-family="sans-serif" font-size="12.5" font-weight="900">JS</text>'
         '</g>'),
        ("Docker", "#2496ED",
         '<g transform="translate(0,2)">'
         '<rect x="4" y="8" width="3.5" height="3" rx="0.5" fill="#2496ED"/>'
         '<rect x="8.5" y="8" width="3.5" height="3" rx="0.5" fill="#2496ED"/>'
         '<rect x="13" y="8" width="3.5" height="3" rx="0.5" fill="#2496ED"/>'
         '<rect x="8.5" y="4.2" width="3.5" height="3" rx="0.5" fill="#2496ED"/>'
         '<rect x="13" y="4.2" width="3.5" height="3" rx="0.5" fill="#2496ED"/>'
         '<path fill="#2496ED" d="M2 12.2h18.5c1.6-.1 3-.9 3.6-2.1 1 .7 2.2.7 3 .4-.2 2.4-1.8 4.4-3.6 5.2-1.9 3.2-5.5 5.1-10.3 5.1-6.5 0-11.2-3.4-11.2-8.6z"/>'
         '<circle cx="7.5" cy="15.8" r="1" fill="#0b0b0f"/>'
         '</g>'),
        ("Nginx", "#009639",
         '<g transform="translate(1,1)">'
         '<polygon points="13,1 24,7.2 24,19.8 13,26 2,19.8 2,7.2" fill="#009639" />'
         '<path fill="none" stroke="#ffffff" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" d="M8.5 18.5v-10l9 10v-10"/>'
         '</g>'),
        ("Ubuntu", "#E95420",
         '<g transform="translate(1,1)">'
         '<circle cx="13" cy="13" r="12" fill="#E95420" />'
         '<circle cx="13" cy="13" r="5.5" fill="none" stroke="#ffffff" stroke-width="2.1" />'
         '<circle cx="6.2" cy="13" r="2.2" fill="#ffffff" stroke="#E95420" stroke-width="1" />'
         '<circle cx="16.5" cy="7" r="2.2" fill="#ffffff" stroke="#E95420" stroke-width="1" />'
         '<circle cx="16.5" cy="19" r="2.2" fill="#ffffff" stroke="#E95420" stroke-width="1" />'
         '</g>'),
        ("Git", "#F05032",
         '<g transform="translate(1,1)">'
         '<rect x="4" y="4" width="18" height="18" rx="3" transform="rotate(45 13 13)" fill="#F05032" />'
         '<circle cx="13" cy="8.2" r="1.8" fill="#ffffff"/>'
         '<circle cx="13" cy="17.8" r="1.8" fill="#ffffff"/>'
         '<circle cx="17.2" cy="13" r="1.8" fill="#ffffff"/>'
         '<path stroke="#ffffff" stroke-width="1.8" d="M13 8.2v9.6M13 8.2l4.2 4.8"/>'
         '</g>'),
        ("VS Code", "#007ACC",
         '<g transform="translate(2,2) scale(1.0)">'
         '<path fill="#007ACC" d="M23.15 2.59L18.21.21a1.5 1.5 0 0 0-1.71.29l-9.46 8.63-4.12-3.13a1 1 0 0 0-1.28.06L.33 7.26a1 1 0 0 0 0 1.48L3.9 12 .33 15.26a1 1 0 0 0 0 1.48l1.32 1.2a1 1 0 0 0 1.28.06l4.12-3.13 9.46 8.63a1.5 1.5 0 0 0 1.7.29l4.94-2.38A1.5 1.5 0 0 0 24 20.06V3.94a1.5 1.5 0 0 0-.85-1.35zm-5.15 14.86L10.83 12 18 6.55v10.9z"/>'
         '</g>'),
    ]

    cards = []
    card_w = 76
    card_h = 98
    gap = 8
    start_x = 24
    y = 70

    for idx, (label, accent, icon_svg) in enumerate(items):
        x = start_x + idx * (card_w + gap)
        ix = x + (card_w - 28) / 2
        iy = y + 20
        delay = idx * 0.22
        cards.append(
            f'<g class="tile-wave" style="animation-delay:{delay:.2f}s">'
            f'<rect x="{x}" y="{y}" width="{card_w}" height="{card_h}" rx="10" fill="#121218" stroke="#22222c" stroke-width="1" />'
            f'<line x1="{x + 14}" y1="{y + 1.5}" x2="{x + card_w - 14}" y2="{y + 1.5}" stroke="{accent}" stroke-width="2" class="accent-bar" style="animation-delay:{delay:.2f}s" />'
            f'<g transform="translate({ix:.1f},{iy:.1f})">{icon_svg}</g>'
            f'<text x="{x + card_w / 2:.1f}" y="{y + 78}" text-anchor="middle" class="mono" fill="#d4d4d8" font-size="10.5">{label}</text>'
            f'</g>'
        )

    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="880" height="192" viewBox="0 0 880 192" fill="none">
  <defs>
    <style>
      .mono {{ font-family: 'JetBrains Mono', 'Fira Code', 'SFMono-Regular', Consolas, 'Liberation Mono', Menlo, monospace; }}
      .tile-wave {{
        animation: tileFloat 3.6s ease-in-out infinite;
      }}
      .accent-bar {{
        animation: barFlare 3.6s ease-in-out infinite;
      }}
      .cmd-cur {{
        animation: blink 1.1s steps(2, start) infinite;
      }}
      @keyframes tileFloat {{
        0%, 100% {{ transform: translateY(0px); }}
        28% {{ transform: translateY(-5px); }}
        58% {{ transform: translateY(0px); }}
      }}
      @keyframes barFlare {{
        0%, 100% {{ stroke-opacity: 0.35; }}
        28% {{ stroke-opacity: 1; }}
        58% {{ stroke-opacity: 0.35; }}
      }}
      @keyframes blink {{
        0%, 49% {{ opacity: 1; }}
        50%, 100% {{ opacity: 0.1; }}
      }}
    </style>
  </defs>

  <rect x="1" y="1" width="878" height="190" rx="14" fill="#0b0b0f" stroke="#22222b" stroke-width="1.2" />

  <rect x="24" y="21" width="10" height="10" rx="2" fill="#ef4444" />
  <text x="42" y="30" class="mono" fill="#f4f4f5" font-size="13.5" font-weight="700">stack</text>
  <text x="96" y="30" class="mono" fill="#6b7280" font-size="12">ls ~/stack | wc -l</text>
  <text x="234" y="30" class="mono" fill="#a1a1aa" font-size="12" font-weight="600">{len(items)}</text>
  <rect x="254" y="20" width="6.5" height="12" rx="1.2" fill="#ef4444" class="cmd-cur" />
  <text x="854" y="30" text-anchor="end" class="mono" fill="#52525b" font-size="11.5">languages · frameworks · infra</text>
  <line x1="24" y1="48" x2="856" y2="48" stroke="#1b1b24" stroke-width="1" />

  {"".join(cards)}
</svg>
'''
    (ASSETS_DIR / "stack.svg").write_text(svg, encoding="utf-8")


# ---------------------------------------------------------------------------
# 4. ANIMATED STATS + LANGUAGES WAFFLE SVG (880 x 264)
#    - Left: Equalizer-style pulsing stacked crimson pixel bars
#    - Right: 10x10 diagonal-ripple code language matrix (NO Docker, NO Java!)
# ---------------------------------------------------------------------------
def generate_stats_languages_svg(data, contrib_info):
    user = data["user"]
    total_stars = sum(r.get("stargazers_count", 0) for r in data.get("repos", []))
    contribs = contrib_info["total"]
    commits = data.get("commits_count") or 0
    repos = user.get("public_repos", len(data.get("repos", [])))
    prs = data.get("prs_count") or 0
    followers = user.get("followers", 0)

    if total_stars > followers:
        metrics = [
            ("contribs", contribs),
            ("commits", commits),
            ("repos", repos),
            ("stars", total_stars),
            ("PRs", prs),
        ]
    else:
        metrics = [
            ("contribs", contribs),
            ("commits", commits),
            ("repos", repos),
            ("followers", followers),
            ("PRs", prs),
        ]

    max_val = max((v for _, v in metrics), default=1) or 1
    max_blocks = 12
    bar_w = 50
    block_h = 8.5
    block_gap = 2.8
    base_y = 214
    bar_xs = [36, 114, 192, 270, 348]

    block_shades = [
        "#580f14", "#6b1217", "#7f161b", "#921a1e",
        "#a61d22", "#b92025", "#cc2429", "#dc2626",
        "#e82f2c", "#f23833", "#fa423c", "#ff524b",
    ]

    bar_elems = []
    for col_idx, ((label, val), bx) in enumerate(zip(metrics, bar_xs)):
        if val <= 0:
            n_blocks = 1
        else:
            log_ratio = math.log1p(val) / math.log1p(max_val)
            lin_ratio = val / max_val
            ratio = 0.50 * log_ratio + 0.50 * lin_ratio
            n_blocks = max(2, min(max_blocks, int(round(ratio * max_blocks))))

        top_y = base_y - n_blocks * (block_h + block_gap)
        bar_elems.append(
            f'<text x="{bx + bar_w / 2:.1f}" y="{top_y - 6:.1f}" text-anchor="middle" class="mono" fill="#f4f4f5" font-size="12.5" font-weight="700">{val:,}</text>'
        )
        for b in range(n_blocks):
            by = base_y - (b + 1) * (block_h + block_gap)
            shade_idx = min(len(block_shades) - 1, int(b * (len(block_shades) - 1) / max(1, n_blocks - 1)))
            fill = block_shades[shade_idx] if val > 0 else "#1c1c24"
            eq_delay = col_idx * 0.25 + b * 0.11
            cls = "eq-cap" if b == n_blocks - 1 else "eq-blk"
            bar_elems.append(
                f'<rect x="{bx}" y="{by:.1f}" width="{bar_w}" height="{block_h}" rx="2" '
                f'fill="{fill}" class="{cls}" style="animation-delay:{eq_delay:.2f}s" />'
            )
        bar_elems.append(
            f'<text x="{bx + bar_w / 2:.1f}" y="236" text-anchor="middle" class="mono" fill="#8b949e" font-size="11">{label}</text>'
        )

    # Strictly REAL programming & web languages (NO Dockerfile, NO Shell, NO Java, NO Jupyter JSON)
    raw = {}
    for rname, ldict in data.get("repo_languages", {}).items():
        if not isinstance(ldict, dict):
            continue
        for k, v in ldict.items():
            if k in EXCLUDED_LANGUAGES:
                continue
            # Exclude auto-generated JupyterBook HTML build artifacts in proyek_sain_data
            if rname == "proyek_sain_data" and k == "HTML":
                continue
            raw[k] = raw.get(k, 0) + v

    tot_bytes = sum(raw.values()) or 1
    sorted_langs = sorted(raw.items(), key=lambda x: -x[1])[:6]

    waffle_palette = ["#ff3b30", "#cc2429", "#8a181e", "#e4e4e7", "#9ca3af", "#52525b"]

    exact_cells = [(name, val / tot_bytes * 100.0) for name, val in sorted_langs]
    int_cells = [max(1, int(math.floor(pct))) for _, pct in exact_cells]
    diff = 100 - sum(int_cells)
    remainders = sorted(
        range(len(exact_cells)),
        key=lambda i: exact_cells[i][1] - math.floor(exact_cells[i][1]),
        reverse=True,
    )
    for idx in remainders:
        if diff == 0:
            break
        if diff > 0:
            int_cells[idx] += 1
            diff -= 1
        elif diff < 0 and int_cells[idx] > 1:
            int_cells[idx] -= 1
            diff += 1

    cell_colors = []
    for i, cnt in enumerate(int_cells):
        cell_colors.extend([waffle_palette[i % len(waffle_palette)]] * cnt)
    cell_colors = cell_colors[:100]

    waffle_rects = []
    wx0, wy0 = 474, 72
    w_sq = 13.5
    w_step = 16.4
    for idx, col in enumerate(cell_colors):
        r = idx // 10
        c = idx % 10
        rx = wx0 + c * w_step
        ry = wy0 + r * w_step
        delay = (r + c) * 0.08
        waffle_rects.append(
            f'<rect x="{rx:.1f}" y="{ry:.1f}" width="{w_sq}" height="{w_sq}" rx="2.4" '
            f'fill="{col}" class="wf-cell" style="animation-delay:{delay:.2f}s" />'
        )

    legend_elems = []
    lx = 660
    ly0 = 86
    l_gap = 26
    for i, (name, pct) in enumerate(exact_cells):
        ly = ly0 + i * l_gap
        col = waffle_palette[i % len(waffle_palette)]
        legend_elems.append(
            f'<rect x="{lx}" y="{ly - 9}" width="10" height="10" rx="2" fill="{col}" class="leg-dot" style="animation-delay:{i*0.3:.2f}s" />'
            f'<text x="{lx + 18}" y="{ly}" class="mono" fill="#e4e4e7" font-size="11.5">{html_mod.escape(name)}</text>'
            f'<text x="854" y="{ly}" text-anchor="end" class="mono" fill="#8b949e" font-size="11.5">{pct:.1f}%</text>'
        )

    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="880" height="264" viewBox="0 0 880 264" fill="none">
  <defs>
    <style>
      .mono {{ font-family: 'JetBrains Mono', 'Fira Code', 'SFMono-Regular', Consolas, 'Liberation Mono', Menlo, monospace; }}
      .eq-blk {{
        animation: eqWave 2.8s ease-in-out infinite;
      }}
      .eq-cap {{
        animation: eqCapGlow 2.8s ease-in-out infinite;
      }}
      .wf-cell {{
        animation: waffleRipple 3.2s ease-in-out infinite;
      }}
      .leg-dot {{
        animation: dotPulse 3.2s ease-in-out infinite;
      }}
      @keyframes eqWave {{
        0%, 100% {{ opacity: 0.78; }}
        45% {{ opacity: 1; }}
      }}
      @keyframes eqCapGlow {{
        0%, 100% {{ opacity: 0.85; transform: translateY(0px); }}
        45% {{ opacity: 1; transform: translateY(-2px); }}
      }}
      @keyframes waffleRipple {{
        0%, 100% {{ opacity: 0.72; }}
        30% {{ opacity: 1; }}
        65% {{ opacity: 0.82; }}
      }}
      @keyframes dotPulse {{
        0%, 100% {{ opacity: 0.75; }}
        50% {{ opacity: 1; }}
      }}
    </style>
  </defs>

  <!-- Left Card: Stats -->
  <rect x="1" y="1" width="430" height="262" rx="14" fill="#0b0b0f" stroke="#22222b" stroke-width="1.2" />
  <rect x="24" y="21" width="10" height="10" rx="2" fill="#ef4444" />
  <text x="42" y="30" class="mono" fill="#f4f4f5" font-size="13.5" font-weight="700">stats</text>
  <text x="408" y="30" text-anchor="end" class="mono" fill="#52525b" font-size="11.5">live github metrics</text>
  <line x1="24" y1="48" x2="408" y2="48" stroke="#1b1b24" stroke-width="1" />
  {"".join(bar_elems)}

  <!-- Right Card: Languages Waffle -->
  <rect x="449" y="1" width="430" height="262" rx="14" fill="#0b0b0f" stroke="#22222b" stroke-width="1.2" />
  <rect x="472" y="21" width="10" height="10" rx="2" fill="#ef4444" />
  <text x="490" y="30" class="mono" fill="#f4f4f5" font-size="13.5" font-weight="700">languages</text>
  <text x="854" y="30" text-anchor="end" class="mono" fill="#52525b" font-size="11.5">programming languages</text>
  <line x1="472" y1="48" x2="856" y2="48" stroke="#1b1b24" stroke-width="1" />
  {"".join(waffle_rects)}
  {"".join(legend_elems)}
</svg>
'''
    (ASSETS_DIR / "stats-languages.svg").write_text(svg, encoding="utf-8")


# ---------------------------------------------------------------------------
# 5. ANIMATED STREAK & 52-WEEK CONTRIBUTION HEATMAP SVG (880 x 204)
#    - Horizontal crimson wave sweeping active cells across 52 weeks
#    - Pulsing streak highlight aura & live counter glow
# ---------------------------------------------------------------------------
def generate_streak_svg(contrib_info):
    days = contrib_info["days"]
    total = contrib_info["total"]
    curr_s = contrib_info["current_streak"]
    curr_r = contrib_info["current_range"]
    long_s = contrib_info["longest_streak"]
    long_r = contrib_info["longest_range"]
    long_dates = contrib_info["longest_dates"]
    curr_dates = contrib_info["current_dates"]

    weeks = []
    cur_week = [None] * 7
    for d_str, lvl, cnt in days:
        dt = datetime.strptime(d_str, "%Y-%m-%d")
        gh_row = (dt.weekday() + 1) % 7
        if gh_row == 0 and any(cur_week):
            weeks.append(cur_week)
            cur_week = [None] * 7
        cur_week[gh_row] = (d_str, lvl, cnt, dt)
    if any(cur_week):
        weeks.append(cur_week)
    weeks = weeks[-53:]

    lvl_colors = {
        0: "#16161e",
        1: "#4c1217",
        2: "#8a1b20",
        3: "#cc252a",
        4: "#ff3b30",
    }

    ox = 54.0
    oy = 80.0
    step = 11.4
    sq = 9.2

    month_labels = []
    last_month = None
    cells_svg = []
    for w_idx, week in enumerate(weeks):
        wx = ox + w_idx * step
        for item in week:
            if item is not None:
                dt = item[3]
                if dt.month != last_month and (w_idx > 0 or dt.day <= 16):
                    if not month_labels or (wx - month_labels[-1][0]) >= 22:
                        month_labels.append((wx, dt.strftime("%b")))
                    last_month = dt.month
                break

        for r_idx, item in enumerate(week):
            if item is None:
                continue
            d_str, lvl, cnt, _ = item
            wy = oy + r_idx * step
            fill = lvl_colors.get(lvl, "#16161e")
            if d_str in long_dates:
                cells_svg.append(
                    f'<rect x="{wx:.1f}" y="{wy:.1f}" width="{sq}" height="{sq}" rx="2" '
                    f'fill="{fill}" stroke="#fca5a5" stroke-width="1" class="streak-hi" />'
                )
            elif d_str in curr_dates:
                cells_svg.append(
                    f'<rect x="{wx:.1f}" y="{wy:.1f}" width="{sq}" height="{sq}" rx="2" '
                    f'fill="{fill}" stroke="#ffffff" stroke-width="1" class="streak-hi" />'
                )
            elif lvl > 0:
                delay = (w_idx % 20) * 0.14 + r_idx * 0.06
                cells_svg.append(
                    f'<rect x="{wx:.1f}" y="{wy:.1f}" width="{sq}" height="{sq}" rx="2" '
                    f'fill="{fill}" class="active-cell" style="animation-delay:{delay:.2f}s" />'
                )
            else:
                cells_svg.append(
                    f'<rect x="{wx:.1f}" y="{wy:.1f}" width="{sq}" height="{sq}" rx="2" fill="{fill}" />'
                )

    months_svg = "".join(
        f'<text x="{mx:.1f}" y="70" class="mono" fill="#6b7280" font-size="10">{ml}</text>'
        for mx, ml in month_labels
    )

    curr_sub = (
        f"current streak · {fmt_short_date(curr_r[0])}"
        if curr_r[0] and curr_r[0] == curr_r[1]
        else (f"current streak · {fmt_short_date(curr_r[0])} - {fmt_short_date(curr_r[1])}" if curr_r[0] else "current streak")
    )
    long_sub = (
        f"longest streak · {fmt_short_date(long_r[0])} - {fmt_short_date(long_r[1])}"
        if long_r[0] and long_r[1]
        else "longest streak"
    )
    curr_unit = "day" if curr_s == 1 else "days"
    long_unit = "day" if long_s == 1 else "days"

    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="880" height="204" viewBox="0 0 880 204" fill="none">
  <defs>
    <style>
      .mono {{ font-family: 'JetBrains Mono', 'Fira Code', 'SFMono-Regular', Consolas, 'Liberation Mono', Menlo, monospace; }}
      .active-cell {{
        animation: cellShimmer 3.2s ease-in-out infinite;
      }}
      .streak-hi {{
        animation: glowCell 2.2s ease-in-out infinite;
      }}
      .total-glow {{
        animation: numPulse 3s ease-in-out infinite;
      }}
      @keyframes cellShimmer {{
        0%, 100% {{ opacity: 0.72; }}
        45% {{ opacity: 1; }}
      }}
      @keyframes glowCell {{
        0%, 100% {{ opacity: 1; }}
        50% {{ opacity: 0.55; }}
      }}
      @keyframes numPulse {{
        0%, 100% {{ fill: #ef4444; }}
        50% {{ fill: #ff6b66; }}
      }}
    </style>
  </defs>

  <rect x="1" y="1" width="878" height="202" rx="14" fill="#0b0b0f" stroke="#22222b" stroke-width="1.2" />

  <rect x="24" y="21" width="10" height="10" rx="2" fill="#ef4444" />
  <text x="42" y="30" class="mono" fill="#f4f4f5" font-size="13.5" font-weight="700">streak</text>
  <text x="104" y="30" class="mono" fill="#6b7280" font-size="12">contribution activity · last 12 months</text>

  <text x="746" y="30" class="mono" fill="#6b7280" font-size="10">Less</text>
  <rect x="776" y="21" width="9" height="9" rx="2" fill="#16161e" />
  <rect x="788" y="21" width="9" height="9" rx="2" fill="#4c1217" />
  <rect x="800" y="21" width="9" height="9" rx="2" fill="#8a1b20" />
  <rect x="812" y="21" width="9" height="9" rx="2" fill="#cc252a" />
  <rect x="824" y="21" width="9" height="9" rx="2" fill="#ff3b30" />
  <text x="838" y="30" class="mono" fill="#6b7280" font-size="10">More</text>

  <line x1="24" y1="48" x2="856" y2="48" stroke="#1b1b24" stroke-width="1" />

  <text x="24" y="99" class="mono" fill="#6b7280" font-size="9.5">Mon</text>
  <text x="24" y="122" class="mono" fill="#6b7280" font-size="9.5">Wed</text>
  <text x="24" y="145" class="mono" fill="#6b7280" font-size="9.5">Fri</text>

  {months_svg}
  {"".join(cells_svg)}

  <line x1="674" y1="62" x2="674" y2="184" stroke="#1b1b24" stroke-width="1" />

  <text x="692" y="88" class="mono total-glow" fill="#ef4444" font-size="22" font-weight="700">{total:,}</text>
  <text x="692" y="103" class="mono" fill="#8b949e" font-size="10.5">contributions this year</text>

  <text x="692" y="132" class="mono" fill="#f4f4f5" font-size="15.5" font-weight="700">{curr_s} {curr_unit}</text>
  <text x="692" y="146" class="mono" fill="#71717a" font-size="10">{html_mod.escape(curr_sub)}</text>

  <text x="692" y="173" class="mono" fill="#f4f4f5" font-size="15.5" font-weight="700">{long_s} {long_unit}</text>
  <text x="692" y="187" class="mono" fill="#71717a" font-size="10">{html_mod.escape(long_sub)}</text>
</svg>
'''
    (ASSETS_DIR / "streak.svg").write_text(svg, encoding="utf-8")


# ---------------------------------------------------------------------------
# 6. ANIMATED PROJECTS HEADER + 4 CLICKABLE FEATURED PROJECT CARDS
#    - Sweeping crimson laser line across top of each card
#    - Live pulsing status dot on LIVE / PAGES badges
# ---------------------------------------------------------------------------
def generate_projects_svgs():
    header_svg = '''<svg xmlns="http://www.w3.org/2000/svg" width="880" height="46" viewBox="0 0 880 46" fill="none">
  <defs>
    <linearGradient id="hdrLaser" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0%" stop-color="#ef4444" stop-opacity="0" />
      <stop offset="50%" stop-color="#ff5c57" stop-opacity="0.9" />
      <stop offset="100%" stop-color="#ef4444" stop-opacity="0" />
    </linearGradient>
    <clipPath id="hdrClip">
      <rect x="1" y="1" width="878" height="44" rx="12" />
    </clipPath>
    <style>
      .mono { font-family: 'JetBrains Mono', 'Fira Code', 'SFMono-Regular', Consolas, 'Liberation Mono', Menlo, monospace; }
      .hdr-sweep { animation: sweep 5.2s linear infinite; }
      .sq-pulse { animation: pulse 2.2s ease-in-out infinite; }
      @keyframes sweep { 0% { transform: translateX(-220px); } 100% { transform: translateX(920px); } }
      @keyframes pulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.4; } }
    </style>
  </defs>
  <rect x="1" y="1" width="878" height="44" rx="12" fill="#0b0b0f" stroke="#22222b" stroke-width="1.2" />
  <g clip-path="url(#hdrClip)">
    <rect x="0" y="1" width="200" height="2" fill="url(#hdrLaser)" class="hdr-sweep" />
  </g>
  <rect x="24" y="18" width="10" height="10" rx="2" fill="#ef4444" class="sq-pulse" />
  <text x="42" y="27" class="mono" fill="#f4f4f5" font-size="13.5" font-weight="700">projects</text>
  <text x="122" y="27" class="mono" fill="#6b7280" font-size="12">gh repo list --featured</text>
  <text x="854" y="27" text-anchor="end" class="mono" fill="#52525b" font-size="11.5">click any card to open repo ↗</text>
</svg>
'''
    (ASSETS_DIR / "projects-header.svg").write_text(header_svg, encoding="utf-8")

    projects = [
        (
            "project-yuris.svg",
            "search_engine_yuris",
            "LIVE",
            "Hybrid search engine combining BM25 + LSA 128D,",
            "tuned for low-memory containerized deployment.",
            "Blade · PHP",
            "#FF2D20",
            ["Python", "Docker", "SnapDeploy"],
            0.0,
        ),
        (
            "project-psd.svg",
            "proyek_sain_data",
            "PAGES",
            "CRISP-DM data science & ML deployment hub",
            "covering audio, image & land-cover pipelines.",
            "Python",
            "#3776AB",
            ["Jupyter", "Docker", "GitHub Pages"],
            1.1,
        ),
        (
            "project-rpc.svg",
            "room-book_RPC",
            "PUBLIC",
            "Containerized RPC room-booking architecture",
            "with Django backend, JS client & Nginx proxy.",
            "Python · JS",
            "#F7DF1E",
            ["Django", "Docker", "Nginx"],
            2.2,
        ),
        (
            "project-sentinel.svg",
            "sentinel2-jatim-lulc-app",
            "PUBLIC",
            "Sentinel-2 East Java land-use & land-cover",
            "classification app with satellite basemaps.",
            "Python",
            "#3776AB",
            ["LULC", "GIS", "ML"],
            3.3,
        ),
    ]

    for fname, repo, badge, line1, line2, lang_lbl, lang_col, tags, laser_delay in projects:
        is_live = badge in ("LIVE", "PAGES")
        badge_bg = "#3b0d11" if is_live else "#16161f"
        badge_stroke = "#ef4444" if is_live else "#2a2a36"
        badge_txt = "#fca5a5" if is_live else "#9ca3af"
        badge_w = 60 if is_live else 54
        badge_x = 410 - badge_w
        live_dot = (
            f'<circle cx="{badge_x + 11}" cy="29" r="3" fill="#ff5c57" class="beacon" />'
            if is_live
            else ""
        )
        badge_text_x = badge_x + (36 if is_live else badge_w / 2)

        tag_elems = []
        tx = 22
        tag_elems.append(f'<circle cx="{tx + 4}" cy="112" r="4" fill="{lang_col}" />')
        tag_elems.append(f'<text x="{tx + 14}" y="116" class="mono" fill="#d4d4d8" font-size="10.5">{html_mod.escape(lang_lbl)}</text>')
        tx += 14 + len(lang_lbl) * 6.5 + 14

        for t in tags:
            tw = len(t) * 6.2 + 14
            if tx + tw > 410:
                break
            tag_elems.append(
                f'<rect x="{tx:.1f}" y="101" width="{tw:.1f}" height="20" rx="5" fill="#14141c" stroke="#252530" stroke-width="1" />'
                f'<text x="{tx + tw / 2:.1f}" y="114.5" text-anchor="middle" class="mono" fill="#a1a1aa" font-size="10">{html_mod.escape(t)}</text>'
            )
            tx += tw + 7

        card_svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="432" height="140" viewBox="0 0 432 140" fill="none">
  <defs>
    <linearGradient id="cLaser" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0%" stop-color="#ef4444" stop-opacity="0" />
      <stop offset="50%" stop-color="#ff5c57" stop-opacity="0.95" />
      <stop offset="100%" stop-color="#ef4444" stop-opacity="0" />
    </linearGradient>
    <clipPath id="cClip">
      <rect x="1" y="1" width="430" height="138" rx="12" />
    </clipPath>
    <style>
      .mono {{ font-family: 'JetBrains Mono', 'Fira Code', 'SFMono-Regular', Consolas, 'Liberation Mono', Menlo, monospace; }}
      .sans {{ font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif; }}
      .card-laser {{
        animation: cSweep 4.4s linear infinite;
        animation-delay: {laser_delay:.1f}s;
      }}
      .beacon {{
        animation: bPulse 1.8s ease-in-out infinite;
      }}
      @keyframes cSweep {{
        0% {{ transform: translateX(-160px); }}
        100% {{ transform: translateX(460px); }}
      }}
      @keyframes bPulse {{
        0%, 100% {{ opacity: 1; }}
        50% {{ opacity: 0.25; }}
      }}
    </style>
  </defs>

  <rect x="1" y="1" width="430" height="138" rx="12" fill="#0b0b0f" stroke="#22222b" stroke-width="1.2" />
  <g clip-path="url(#cClip)">
    <rect x="0" y="1" width="140" height="2" fill="url(#cLaser)" class="card-laser" />
  </g>

  <path d="M22 22h11a1.5 1.5 0 0 1 1.5 1.5v13a1.5 1.5 0 0 1-1.5 1.5H22a2 2 0 0 1-2-2V24a2 2 0 0 1 2-2zm1 3v9.5h9V25h-9z" fill="#6b7280" />
  <text x="42" y="34" class="mono" fill="#ff4b45" font-size="14" font-weight="700">{html_mod.escape(repo)}</text>

  <rect x="{badge_x}" y="19" width="{badge_w}" height="20" rx="10" fill="{badge_bg}" stroke="{badge_stroke}" stroke-width="1" />
  {live_dot}
  <text x="{badge_text_x:.1f}" y="32.5" text-anchor="middle" class="mono" fill="{badge_txt}" font-size="9.5" font-weight="600">{badge}</text>

  <text x="22" y="62" class="sans" fill="#d4d4d8" font-size="12.5">{html_mod.escape(line1)}</text>
  <text x="22" y="81" class="sans" fill="#9ca3af" font-size="12.5">{html_mod.escape(line2)}</text>

  {"".join(tag_elems)}
</svg>
'''
        (ASSETS_DIR / fname).write_text(card_svg, encoding="utf-8")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache-dir", help="Read github_data.json, contributions.html, avatar.png from directory")
    parser.add_argument("--snapshot", action="store_true", help="Generate offline from scripts/github_snapshot.json")
    parser.add_argument("--live", action="store_true", help="Fetch live data from GitHub API (safe fallback on rate limit)")
    args = parser.parse_args()

    ASSETS_DIR.mkdir(parents=True, exist_ok=True)

    if args.live:
        token = os.environ.get("GITHUB_TOKEN")
        if token:
            data, contrib_info = fetch_live_graphql(token)
            save_snapshot(data)
            save_contrib_snapshot(contrib_info)
        else:
            data, contrib_info, full_ok = fetch_live_rest(None)
            if full_ok:
                save_snapshot(data)
            save_contrib_snapshot(contrib_info)
        avatar_matrix = build_avatar_matrix(None)
    elif args.cache_dir:
        cdir = Path(args.cache_dir)
        data = json.loads((cdir / "github_data.json").read_text(encoding="utf-8"))
        contrib_html = (cdir / "contributions.html").read_text(encoding="utf-8")
        contrib_info = parse_contributions(contrib_html)
        save_contrib_snapshot(contrib_info)
        avatar_matrix = build_avatar_matrix(cdir / "avatar.png")
    elif args.snapshot:
        data = load_snapshot()
        if not data:
            raise SystemExit("scripts/github_snapshot.json not found.")
        contrib_info = load_contrib_snapshot()
        avatar_matrix = build_avatar_matrix(None)
    else:
        raise SystemExit("Provide --live, --snapshot, or --cache-dir <dir>")

    generate_hero_svg(data, avatar_matrix)
    generate_about_svg()
    generate_stack_svg()
    generate_stats_languages_svg(data, contrib_info)
    generate_streak_svg(contrib_info)
    generate_projects_svgs()
    print("Successfully generated all animated SVG assets in", ASSETS_DIR)


if __name__ == "__main__":
    main()
