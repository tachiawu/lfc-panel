#!/usr/bin/env python3
"""
T030 利物浦赛程提醒与资讯面板 - 路径 2 数据抓取脚本
输出严格对齐 lfc-status.json (schema_version: 1)

数据源策略：
1. 若环境变量 FOOTBALL_DATA_API_KEY 已配置，优先使用 football-data.org v4 API（免费档 10 req/min）。
2. 否则自动使用 ESPN 公开 Soccer API（免 Key、支持英超与欧冠赛程、英超积分榜与球队资讯）。

红线约定：
- 绝不覆盖已有文件中的 `manual` 字段。
- 抓取失败时保留旧文件并以非零状态码退出，避免空数据覆盖。
- 所有时间统一为 ISO 8601 北京时间 (+08:00)。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

TZ_SHANGHAI = timezone(timedelta(hours=8))
DEFAULT_WATCH = {"label": "咪咕视频", "url": "https://www.miguvideo.com/"}

# 大陆通用简体中文译名映射（英超 + 常见欧冠/英冠杯赛对手）
TEAM_ZH: dict[str, str] = {
    "Liverpool": "利物浦",
    "Liverpool FC": "利物浦",
    "Arsenal": "阿森纳",
    "Arsenal FC": "阿森纳",
    "Manchester City": "曼城",
    "Manchester City FC": "曼城",
    "Manchester United": "曼联",
    "Manchester United FC": "曼联",
    "Chelsea": "切尔西",
    "Chelsea FC": "切尔西",
    "Tottenham Hotspur": "托特纳姆热刺",
    "Tottenham Hotspur FC": "托特纳姆热刺",
    "Newcastle United": "纽卡斯尔联",
    "Newcastle United FC": "纽卡斯尔联",
    "Aston Villa": "阿斯顿维拉",
    "Aston Villa FC": "阿斯顿维拉",
    "Brighton & Hove Albion": "布莱顿",
    "Brighton & Hove Albion FC": "布莱顿",
    "West Ham United": "西汉姆联",
    "West Ham United FC": "西汉姆联",
    "Fulham": "富勒姆",
    "Fulham FC": "富勒姆",
    "Brentford": "布伦特福德",
    "Brentford FC": "布伦特福德",
    "Crystal Palace": "水晶宫",
    "Crystal Palace FC": "水晶宫",
    "Everton": "埃弗顿",
    "Everton FC": "埃弗顿",
    "Nottingham Forest": "诺丁汉森林",
    "Nottingham Forest FC": "诺丁汉森林",
    "AFC Bournemouth": "伯恩茅斯",
    "Bournemouth": "伯恩茅斯",
    "Wolverhampton Wanderers": "狼队",
    "Wolverhampton Wanderers FC": "狼队",
    "Leicester City": "莱斯特城",
    "Leicester City FC": "莱斯特城",
    "Southampton": "南安普顿",
    "Southampton FC": "南安普顿",
    "Ipswich Town": "伊普斯维奇",
    "Ipswich Town FC": "伊普斯维奇",
    "Leeds United": "利兹联",
    "Leeds United FC": "利兹联",
    "Burnley": "伯恩利",
    "Burnley FC": "伯恩利",
    "Sunderland": "桑德兰",
    "Sunderland AFC": "桑德兰",
    "Hull City": "赫尔城",
    "Hull City AFC": "赫尔城",
    "Coventry City": "考文垂",
    "Coventry City FC": "考文垂",
    "Sheffield United": "谢菲尔德联",
    "Norwich City": "诺维奇",
    "Real Madrid": "皇家马德里",
    "FC Barcelona": "巴塞罗那",
    "Barcelona": "巴塞罗那",
    "Bayern Munich": "拜仁慕尼黑",
    "FC Bayern München": "拜仁慕尼黑",
    "Paris Saint-Germain": "巴黎圣日耳曼",
    "Inter Milan": "国际米兰",
    "Internazionale": "国际米兰",
    "AC Milan": "AC米兰",
    "Juventus": "尤文图斯",
    "Atletico Madrid": "马德里竞技",
    "Atlético Madrid": "马德里竞技",
    "Borussia Dortmund": "多特蒙德",
    "Bayer Leverkusen": "勒沃库森",
    "FC Porto": "波尔图",
    "Porto": "波尔图",
    "Benfica": "本菲卡",
    "Sporting CP": "葡萄牙体育",
    "PSV Eindhoven": "埃因霍温",
    "Ajax": "阿贾克斯",
    "Feyenoord": "费耶诺德",
    "Celtic": "凯尔特人",
    "RB Leipzig": "RB莱比锡",
    "AS Monaco": "摩纳哥",
    "Lille": "里尔",
    "Lens": "朗斯",
    "RC Lens": "朗斯",
    "Bologna": "博洛尼亚",
    "Girona": "赫罗纳",
    "Atalanta": "亚特兰大",
    "Galatasaray": "加拉塔萨雷",
}

COMPETITION_ZH: dict[str, str] = {
    "Premier League": "英超",
    "English Premier League": "英超",
    "UEFA Champions League": "欧冠",
    "FA Cup": "足总杯",
    "English FA Cup": "足总杯",
    "EFL Cup": "联赛杯",
    "Carabao Cup": "联赛杯",
    "English Carabao Cup": "联赛杯",
    "Community Shield": "社区盾",
}


def to_zh_team(name: str) -> str:
    if not name:
        return "未知球队"
    if name in TEAM_ZH:
        return TEAM_ZH[name]
    cleaned = name.replace(" FC", "").replace(" AFC", "").strip()
    return TEAM_ZH.get(cleaned, name)


def to_zh_comp(name: str) -> str:
    return COMPETITION_ZH.get(name, name or "赛事")


def to_beijing_iso(iso_str: str) -> str:
    if not iso_str:
        return ""
    s = iso_str.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(TZ_SHANGHAI).isoformat(timespec="seconds")


def http_get_json(url: str, headers: dict[str, str] | None = None, timeout: int = 20) -> Any:
    req_headers = {"User-Agent": "T030-LFC-Panel/1.0 (Mozilla/5.0)"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def map_espn_status(state: str, name: str) -> str:
    st = (state or "").lower()
    nm = (name or "").upper()
    if "POSTPONED" in nm or "CANCELED" in nm:
        return "postponed"
    if st == "in":
        return "live"
    if st == "post":
        return "finished"
    return "scheduled"


def map_fd_status(status: str) -> str:
    s = (status or "").upper()
    if s in {"IN_PLAY", "PAUSED", "LIVE"}:
        return "live"
    if s in {"FINISHED", "AWARDED"}:
        return "finished"
    if s in {"POSTPONED", "SUSPENDED", "CANCELLED"}:
        return "postponed"
    return "scheduled"


def fetch_from_football_data(api_key: str) -> dict[str, Any]:
    headers = {"X-Auth-Token": api_key}
    matches_resp = http_get_json("https://api.football-data.org/v4/teams/64/matches?limit=40", headers=headers)
    standings_resp = http_get_json("https://api.football-data.org/v4/competitions/PL/standings", headers=headers)

    fixtures: list[dict[str, Any]] = []
    next_match_obj: dict[str, Any] | None = None
    now = datetime.now(TZ_SHANGHAI)

    for m in matches_resp.get("matches", []):
        comp_en = m.get("competition", {}).get("name", "Premier League")
        comp_zh = to_zh_comp(comp_en)
        kickoff = to_beijing_iso(m.get("utcDate", ""))
        home_en = m.get("homeTeam", {}).get("name", "")
        away_en = m.get("awayTeam", {}).get("name", "")
        home_zh = to_zh_team(home_en)
        away_zh = to_zh_team(away_en)
        status = map_fd_status(m.get("status", ""))
        ft = m.get("score", {}).get("fullTime", {})
        score = None
        if status in {"live", "finished"} and ft.get("home") is not None and ft.get("away") is not None:
            score = {"home": int(ft["home"]), "away": int(ft["away"])}
        round_num = m.get("matchday")
        venue = m.get("venue") or ("Anfield" if "Liverpool" in home_en else "客场")

        item = {
            "competition": comp_en,
            "competition_zh": comp_zh,
            "round": round_num,
            "kickoff": kickoff,
            "home_zh": home_zh,
            "away_zh": away_zh,
            "venue": venue,
            "status": status,
            "score": score,
        }
        fixtures.append(item)

        if next_match_obj is None and status in {"scheduled", "live"} and kickoff:
            try:
                if datetime.fromisoformat(kickoff) >= now - timedelta(hours=3):
                    next_match_obj = {
                        "competition": comp_en,
                        "competition_zh": comp_zh,
                        "round": round_num,
                        "kickoff": kickoff,
                        "venue": venue,
                        "home": {"name": home_en, "name_zh": home_zh},
                        "away": {"name": away_en, "name_zh": away_zh},
                        "status": status,
                        "score": score,
                        "watch": DEFAULT_WATCH,
                    }
            except ValueError:
                pass

    standings: list[dict[str, Any]] = []
    for table in standings_resp.get("standings", []):
        if table.get("type") == "TOTAL":
            for row in table.get("table", []):
                team_en = row.get("team", {}).get("name", "")
                standings.append({
                    "rank": int(row["position"]),
                    "team_zh": to_zh_team(team_en),
                    "played": int(row["playedGames"]),
                    "won": int(row["won"]),
                    "drawn": int(row["draw"]),
                    "lost": int(row["lost"]),
                    "gf": int(row["goalsFor"]),
                    "ga": int(row["goalsAgainst"]),
                    "gd": int(row["goalDifference"]),
                    "points": int(row["points"]),
                })
            break

    return {
        "source": "football-data.org v4 API（自动抓取）",
        "next_match": next_match_obj,
        "fixtures": fixtures,
        "standings": standings,
        "news": [],
    }


def fetch_from_espn() -> dict[str, Any]:
    # 1) 赛程：英超 + 欧冠（同时拉取已赛战绩与 fixture=true 未来赛程）
    raw_events: list[tuple[str, dict[str, Any]]] = []
    for league_code, comp_en in [("eng.1", "Premier League"), ("uefa.champions", "UEFA Champions League")]:
        for suffix in ("", "?fixture=true"):
            try:
                data = http_get_json(f"https://site.api.espn.com/apis/site/v2/sports/soccer/{league_code}/teams/364/schedule{suffix}")
                for ev in data.get("events", []):
                    raw_events.append((comp_en, ev))
            except Exception as exc:
                if league_code == "eng.1" and suffix == "?fixture=true":
                    raise RuntimeError(f"ESPN 英超未来赛程抓取失败: {exc}") from exc

    seen_ids: set[str] = set()
    parsed: list[tuple[str, dict[str, Any], dict[str, Any]]] = []

    for comp_en, ev in raw_events:
        ev_id = str(ev.get("id", ""))
        if ev_id and ev_id in seen_ids:
            continue
        if ev_id:
            seen_ids.add(ev_id)

        comp_zh = to_zh_comp(comp_en)
        kickoff = to_beijing_iso(ev.get("date", ""))
        competitions = ev.get("competitions", [])
        if not competitions:
            continue
        c0 = competitions[0]
        competitors = c0.get("competitors", [])
        home_c = next((c for c in competitors if c.get("homeAway") == "home"), None)
        away_c = next((c for c in competitors if c.get("homeAway") == "away"), None)
        if not home_c or not away_c:
            continue

        home_en = home_c.get("team", {}).get("displayName", "")
        away_en = away_c.get("team", {}).get("displayName", "")
        home_zh = to_zh_team(home_en)
        away_zh = to_zh_team(away_en)

        st_type = c0.get("status", {}).get("type", {})
        status = map_espn_status(st_type.get("state", ""), st_type.get("name", ""))

        score = None
        if status in {"live", "finished"}:
            try:
                hs = home_c.get("score")
                as_ = away_c.get("score")
                if isinstance(hs, dict):
                    hs = hs.get("value")
                if isinstance(as_, dict):
                    as_ = as_.get("value")
                if hs is not None and as_ is not None:
                    score = {"home": int(float(hs)), "away": int(float(as_))}
            except (TypeError, ValueError):
                score = None

        venue = c0.get("venue", {}).get("fullName") or ("Anfield" if "Liverpool" in home_en else "")
        round_num = ev.get("week", {}).get("number")

        fixture_item = {
            "competition_zh": comp_zh,
            "round": round_num,
            "kickoff": kickoff,
            "home_zh": home_zh,
            "away_zh": away_zh,
            "venue": venue,
            "status": status,
            "score": score,
        }
        next_candidate = {
            "competition": comp_en,
            "competition_zh": comp_zh,
            "round": round_num,
            "kickoff": kickoff,
            "venue": venue,
            "home": {"name": home_en, "name_zh": home_zh},
            "away": {"name": away_en, "name_zh": away_zh},
            "status": status,
            "score": score,
            "watch": DEFAULT_WATCH,
        }
        parsed.append((kickoff, fixture_item, next_candidate))

    parsed.sort(key=lambda x: x[0])
    fixtures = [p[1] for p in parsed]

    now = datetime.now(TZ_SHANGHAI)
    next_match_obj: dict[str, Any] | None = None
    for kickoff, _, cand in parsed:
        if cand["status"] in {"scheduled", "live"} and kickoff:
            try:
                if datetime.fromisoformat(kickoff) >= now - timedelta(hours=3):
                    next_match_obj = cand
                    break
            except ValueError:
                pass
    if next_match_obj is None and parsed:
        next_match_obj = parsed[-1][2]

    # 2) 英超积分榜
    st_data = http_get_json("https://site.api.espn.com/apis/v2/sports/soccer/eng.1/standings")
    entries = st_data.get("children", [{}])[0].get("standings", {}).get("entries", [])
    standings: list[dict[str, Any]] = []
    for idx, entry in enumerate(entries, start=1):
        team_en = entry.get("team", {}).get("displayName", "")
        stats = {s.get("name"): s.get("value") for s in entry.get("stats", [])}
        standings.append({
            "rank": int(stats.get("rank") or idx),
            "team_zh": to_zh_team(team_en),
            "played": int(stats.get("gamesPlayed") or 0),
            "won": int(stats.get("wins") or 0),
            "drawn": int(stats.get("ties") or 0),
            "lost": int(stats.get("losses") or 0),
            "gf": int(stats.get("pointsFor") or 0),
            "ga": int(stats.get("pointsAgainst") or 0),
            "gd": int(stats.get("pointDifferential") or 0),
            "points": int(stats.get("points") or 0),
        })
    standings.sort(key=lambda x: x["rank"])

    # 3) 资讯：国内定向（懂球帝 / 虎扑 / 网易新闻）最多 4 条 + 国际英文原文固定 2 条
    zh_news = fetch_zh_news()[:4]
    en_news: list[dict[str, Any]] = []
    try:
        nw_data = http_get_json("https://site.api.espn.com/apis/site/v2/sports/soccer/eng.1/news?team=364&limit=6")
        for art in nw_data.get("articles", [])[:2]:
            title = (art.get("headline") or "").strip()
            if not title:
                continue
            url = art.get("links", {}).get("web", {}).get("href", "")
            pub = to_beijing_iso(art.get("published", "")) if art.get("published") else ""
            en_news.append({
                "tag": "英文原文",
                "title": title,
                "url": url,
                "published_at": pub,
                "source": "ESPN FC (EN)",
            })
    except Exception:
        pass
    news: list[dict[str, Any]] = zh_news + en_news

    enrich_standings_form(standings, fixtures)

    return {
        "source": "ESPN Soccer API + 懂球帝/虎扑/网易 + 英文外媒（自动抓取）",
        "next_match": next_match_obj,
        "fixtures": fixtures,
        "standings": standings,
        "news": news,
    }


def classify_zh_tag(title: str) -> str:
    if any(k in title for k in ("伤", "停赛", "缺阵", "复出", "红牌", "黄牌", "手术")):
        return "伤停动态"
    if any(k in title for k in ("官宣", "官方", "公告", "续约", "签约", "加盟")):
        return "官方公告"
    return "赛前动态"


def fetch_zh_news() -> list[dict[str, Any]]:
    # 定向检索懂球帝、虎扑、网易新闻的利物浦资讯
    query = "%E5%88%A9%E7%89%A9%E6%B5%A6+(site:dongqiudi.com+OR+site:hupu.com+OR+site:163.com)+when:14d"
    url = f"https://news.google.com/rss/search?q={query}&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "T030-LFC-Panel/1.0 (Mozilla/5.0)"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            xml_text = resp.read().decode("utf-8", errors="ignore")
        root = ET.fromstring(xml_text)
        items: list[dict[str, Any]] = []
        for it in root.findall(".//item")[:10]:
            raw_title = (it.findtext("title") or "").strip()
            if not raw_title:
                continue
            source_name = (it.findtext("source") or "中文体育资讯").strip()
            if " - " in raw_title and raw_title.endswith(source_name):
                raw_title = raw_title[: -(len(source_name) + 3)].strip()
            # 过滤非目标站点
            if any(bad in source_name for bad in ("新华", "新浪", "搜狐", "Sohu", "Sina")):
                continue
            link = (it.findtext("link") or "").strip()
            pub_raw = (it.findtext("pubDate") or "").strip()
            pub_iso = ""
            if pub_raw:
                try:
                    dt = parsedate_to_datetime(pub_raw)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    pub_iso = dt.astimezone(TZ_SHANGHAI).isoformat(timespec="seconds")
                except Exception:
                    pub_iso = ""
            items.append({
                "tag": classify_zh_tag(raw_title),
                "title": raw_title,
                "url": link,
                "published_at": pub_iso,
                "source": source_name,
            })
        return items[:4]
    except Exception:
        return []


def enrich_standings_form(standings: list[dict[str, Any]], fixtures: list[dict[str, Any]]) -> None:
    """根据已结束的英超赛程，为利物浦补充近期 5 场走势与上轮赛果。"""
    pl_finished = [
        f for f in fixtures
        if f.get("competition_zh") == "英超"
        and f.get("status") == "finished"
        and isinstance(f.get("score"), dict)
    ]
    pl_finished.sort(key=lambda x: x.get("kickoff") or "")
    recent = pl_finished[-5:]
    form: list[str] = []
    last_summary = ""
    for f in recent:
        is_home = f.get("home_zh") == "利物浦"
        sc = f["score"]
        gf = sc["home"] if is_home else sc["away"]
        ga = sc["away"] if is_home else sc["home"]
        opp = f.get("away_zh") if is_home else f.get("home_zh")
        if gf > ga:
            res, res_zh = "W", "胜"
        elif gf == ga:
            res, res_zh = "D", "平"
        else:
            res, res_zh = "L", "负"
        form.append(res)
        last_summary = f"{res_zh} {gf}-{ga} {opp}"

    for row in standings:
        if row.get("team_zh") == "利物浦":
            row["form"] = form
            if last_summary:
                row["last_result"] = last_summary
            break


def load_existing(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def main() -> int:
    parser = argparse.ArgumentParser(description="抓取利物浦最新赛程与积分榜并生成 lfc-status.json")
    parser.add_argument(
        "--output",
        default="dashboard/lfc-status.json",
        help="输出 JSON 路径（默认 dashboard/lfc-status.json）",
    )
    parser.add_argument(
        "--mirror",
        default="",
        help="可选镜像输出路径（例如仓库根目录 lfc-status.json）",
    )
    args = parser.parse_args()

    out_path = Path(args.output)
    existing = load_existing(out_path)

    api_key = os.environ.get("FOOTBALL_DATA_API_KEY", "").strip()
    try:
        if api_key:
            fetched = fetch_from_football_data(api_key)
        else:
            fetched = fetch_from_espn()
    except Exception as exc:
        print(f"[ERROR] 抓取失败，保留旧文件不覆盖: {exc}", file=sys.stderr)
        return 1

    if not fetched.get("fixtures") or not fetched.get("standings"):
        print("[ERROR] 抓取结果为空（赛程或积分榜缺失），保留旧文件不覆盖。", file=sys.stderr)
        return 1

    # 严格保留已有 manual 字段与已有 injuries（当抓取源无结构化伤停时）
    preserved_manual = existing.get("manual")
    if not isinstance(preserved_manual, dict):
        preserved_manual = {
            "note": "抓取脚本不得覆盖 manual 内的字段；伤停/资讯无结构化源时放这里手动维护，面板合并渲染。"
        }

    preserved_injuries = existing.get("injuries") if isinstance(existing.get("injuries"), list) else []

    now_iso = datetime.now(TZ_SHANGHAI).isoformat(timespec="seconds")
    payload: dict[str, Any] = {
        "schema_version": 1,
        "updated_at": now_iso,
        "source": fetched["source"],
        "team": {"name": "Liverpool", "name_zh": "利物浦"},
        "next_match": fetched["next_match"],
        "fixtures": fetched["fixtures"],
        "standings": fetched["standings"],
        "injuries": preserved_injuries,
        "news": fetched["news"] if fetched.get("news") else (existing.get("news") or []),
        "manual": preserved_manual,
    }

    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(text, encoding="utf-8")
    print(f"[OK] 已更新 {out_path} (updated_at={now_iso}, fixtures={len(payload['fixtures'])}, standings={len(payload['standings'])})")

    if args.mirror:
        mirror_path = Path(args.mirror)
        mirror_path.parent.mkdir(parents=True, exist_ok=True)
        mirror_path.write_text(text, encoding="utf-8")
        print(f"[OK] 已同步镜像 {mirror_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
