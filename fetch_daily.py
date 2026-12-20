import os
import re
import time
import json
import html
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from datetime import datetime, date
from zoneinfo import ZoneInfo
from urllib.parse import urlparse
import requests
import yfinance as yf
from google import genai
from google.genai import types

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
BARK_RAW = os.environ.get("BARK_KEY", "").strip()
PAGE_URL = "https://amy9292.github.io/us-stock-daily/"

FREE_MODELS = [
    "gemini-3.8-flash",
    "gemini-4-hydrogen",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash",
]

# 分板块权威财经源（CNBC 官方频道 + Yahoo 重点板块标的池）
RSS_FEEDS = [
    {"url": "https://www.cnbc.com/id/19854910/device/rss/rss.html", "source": "CNBC Tech", "hint": "tech"},
    {"url": "https://feeds.finance.yahoo.com/rss/2.0/headline?s=NVDA,AAPL,MSFT,AMZN,GOOGL,META,TSLA,AVGO,AMD,TSM,PLTR,NFLX,CRM,ORCL,MU,INTC,ARM,QCOM,CRWD,UBER&region=US&lang=en-US", "source": "Yahoo Finance", "hint": "tech"},
    {"url": "https://www.cnbc.com/id/100003114/device/rss/rss.html", "source": "CNBC", "hint": "general"},
    {"url": "https://www.cnbc.com/id/15839135/device/rss/rss.html", "source": "CNBC Earnings", "hint": "general"},
    {"url": "https://www.cnbc.com/id/10000664/device/rss/rss.html", "source": "CNBC Finance", "hint": "other"},
    {"url": "https://www.cnbc.com/id/10000108/device/rss/rss.html", "source": "CNBC Health", "hint": "other"},
    {"url": "https://www.cnbc.com/id/10000116/device/rss/rss.html", "source": "CNBC Retail", "hint": "other"},
    {"url": "https://feeds.finance.yahoo.com/rss/2.0/headline?s=LLY,NVO,UNH,COST,WMT,NKE,SBUX,DIS,JPM,GS,COIN,HOOD,XOM,CVX,CAT,BA,GE&region=US&lang=en-US", "source": "Yahoo Finance", "hint": "other"},
]

SPAM_DOMAINS = ("fool.com", "insidermonkey.com", "247wallst.com", "stockstory.org")


class ArticleTextParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip_depth = 0
        self.in_p = False
        self.buf = []
        self.paragraphs = []
        self.meta_desc = ""

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t in ("script", "style", "nav", "footer", "header", "aside", "noscript"):
            self.skip_depth += 1
        elif t == "p" and self.skip_depth == 0:
            self.in_p = True
            self.buf = []
        elif t == "meta":
            d = {k.lower(): (v or "") for k, v in attrs}
            if d.get("property") == "og:description" or d.get("name") == "description":
                if len(d.get("content", "")) > len(self.meta_desc):
                    self.meta_desc = d.get("content", "").strip()

    def handle_endtag(self, tag):
        t = tag.lower()
        if t in ("script", "style", "nav", "footer", "header", "aside", "noscript") and self.skip_depth > 0:
            self.skip_depth -= 1
        elif t == "p" and self.in_p:
            self.in_p = False
            txt = re.sub(r"\s+", " ", "".join(self.buf)).strip()
            if len(txt) >= 45:
                self.paragraphs.append(txt)

    def handle_data(self, data):
        if self.in_p and self.skip_depth == 0:
            self.buf.append(data)


def clean_html_text(raw):
    if not raw:
        return ""
    txt = re.sub(r"<[^>]+>", " ", html.unescape(raw))
    return re.sub(r"\s+", " ", txt).strip()


def detect_source_name(url, default_name):
    host = urlparse(url).netloc.lower().replace("www.", "")
    mapping = {
        "cnbc.com": "CNBC",
        "finance.yahoo.com": "Yahoo Finance",
        "reuters.com": "Reuters",
        "marketwatch.com": "MarketWatch",
        "barrons.com": "Barron's",
        "wsj.com": "WSJ",
        "bloomberg.com": "Bloomberg",
        "apnews.com": "AP News",
    }
    for domain, label in mapping.items():
        if domain in host:
            return label
    return default_name


def ensure_list(data):
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for v in data.values():
            if isinstance(v, list):
                return v
    return []


def generate_json_with_fallback(client, prompt):
    last_err = None
    for _ in range(2):
        for model_name in FREE_MODELS:
            try:
                print(f"正在调用模型通道: {model_name} ...")
                resp = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(response_mime_type="application/json")
                )
                return json.loads(resp.text)
            except Exception as e:
                last_err = e
                print(f"通道 {model_name} 暂忙 ({e})，切换下一条免费通道...")
                time.sleep(2)
    raise last_err


def extract_bark_endpoint(raw_str):
    if not raw_str:
        return None
    if raw_str.startswith("http://") or raw_str.startswith("https://"):
        parsed = urlparse(raw_str)
        parts = [p for p in parsed.path.split("/") if p]
        if parts:
            return f"{parsed.scheme}://{parsed.netloc}/{parts[0]}"
    return f"https://api.day.app/{raw_str.strip('/')}"


def get_market_thermometer():
    out = {
        "spy": {"price": "N/A", "change": "0.0%", "is_up": True},
        "qqq": {"price": "N/A", "change": "0.0%", "is_up": True},
        "vix": {"value": "N/A", "change": "0.0%", "status": "🟢 情绪平稳", "level": "green", "advice": "市场波动正常，聚焦个股估值与位置"},
        "push_line": "🌡️ 大盘温度计加载中"
    }
    try:
        for key, sym in [("spy", "SPY"), ("qqq", "QQQ")]:
            h = yf.Ticker(sym).history(period="5d")
            if len(h) >= 2:
                last_c = float(h["Close"].iloc[-1])
                prev_c = float(h["Close"].iloc[-2])
                pct = (last_c - prev_c) / prev_c * 100
                out[key] = {"price": f"${last_c:.2f}", "change": f"{pct:+.2f}%", "is_up": pct >= 0}

        hv = yf.Ticker("^VIX").history(period="5d")
        if len(hv) >= 2:
            v_last = float(hv["Close"].iloc[-1])
            v_prev = float(hv["Close"].iloc[-2])
            v_pct = (v_last - v_prev) / v_prev * 100
            if v_last >= 25:
                status, level, advice = "🔴 市场恐慌", "red", "VIX高企、全场杀估值，任何利好都严禁追高"
            elif v_last >= 18:
                status, level, advice = "🟡 波动升温", "amber", "大盘分歧加大，追涨极易挨套，宜等回踩企稳"
            else:
                status, level, advice = "🟢 情绪平稳", "green", "大盘情绪平稳，重点排查个股自身高估与财报雷"
            out["vix"] = {
                "value": f"{v_last:.1f}",
                "change": f"{v_pct:+.1f}%",
                "status": status,
                "level": level,
                "advice": advice
            }
        out["push_line"] = f"🌡️ 标普 {out['spy']['change']} | 纳指 {out['qqq']['change']} | VIX {out['vix']['value']} {out['vix']['status']}"
    except Exception as e:
        print("Market thermometer warning:", e)
    return out


def fetch_raw_news():
    articles = []
    seen_titles = set()
    seen_links = set()
    headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}

    for feed in RSS_FEEDS:
        try:
            resp = requests.get(feed["url"], headers=headers, timeout=12)
            root = ET.fromstring(resp.content)
            for item in root.findall(".//item")[:15]:
                title = clean_html_text(item.findtext("title") or "")
                link = (item.findtext("link") or "").strip()
                desc = clean_html_text(item.findtext("description") or "")
                if not title or not link.startswith("http"):
                    continue
                if "/video/" in link.lower() or any(d in link.lower() for d in SPAM_DOMAINS):
                    continue
                norm_title = title.lower()[:65]
                if norm_title in seen_titles or link in seen_links:
                    continue
                seen_titles.add(norm_title)
                seen_links.add(link)
                articles.append({
                    "id": len(articles),
                    "title": title,
                    "link": link,
                    "summary": desc[:320],
                    "source": detect_source_name(link, feed["source"]),
                    "hint": feed["hint"],
                })
        except Exception as e:
            print(f"RSS warning ({feed['source']}):", e)
    return articles[:65]


def fetch_article_excerpt(url, fallback_summary):
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
    }
    try:
        resp = requests.get(url, headers=headers, timeout=8)
        if resp.status_code == 200 and "text/html" in resp.headers.get("Content-Type", ""):
            parser = ArticleTextParser()
            parser.feed(resp.text[:180000])
            body = "\n".join(parser.paragraphs[:7])[:1600]
            if len(body) >= 140:
                return body
            if parser.meta_desc:
                return f"{parser.meta_desc}\n{fallback_summary}".strip()
    except Exception as e:
        print(f"Article fetch fallback ({url[:45]}...):", e)
    return fallback_summary or "（外媒原文含访问限制，请依据标题与导语翻译）"


def select_news_by_sector(client, articles):
    lines = []
    for a in articles:
        lines.append(f"[{a['id']}] ({a['source']} | {a['hint']}) {a['title']} — {a['summary'][:140]}")
    news_block = "\n".join(lines)

    prompt = f"""你是严谨的美股买方分析师，帮新手从今日英文财经报道中筛选真正靠谱、有实质价值的个股新闻（如财报业绩、重大合同、监管动作、核心产品进展、机构评级变化或高热度排雷），剔除无实质内容的凑数软文。

请按两个板块动态筛选（根据今日新闻实际质量决定条数，宁缺毋滥，不要硬凑固定数字，且股票代码不可重复）：
1. "tech"（科技与AI板块：涵盖七巨头、芯片半导体、AI软件云服务、智能硬件等）：选出 **5 到 10 条**；
2. "other"（其他重点板块：涵盖医药生物、消费零售、金融加密、能源工业、交运军工等）：根据今日实际新闻选出 **3 到 5 条**。

只输出严格 JSON 数组，每项必须包含：
- "id": 对应新闻编号整数（必须来自下方列表真实的 [id]）
- "ticker": 对应美股大写代码（如 "NVDA", "LLY", "COST"，只填单只最核心关联美股）
- "sector": 只能填 "tech" 或 "other"
- "sub_sector": 2~4字细分行业（如 "AI芯片"、"云计算"、"医药生物"、"消费零售"、"金融"、"能源"）

候选新闻列表：
{news_block}
"""
    picked_raw = ensure_list(generate_json_with_fallback(client, prompt))
    article_map = {a["id"]: a for a in articles}

    tech_list, other_list = [], []
    used_tickers = set()

    for p in picked_raw:
        try:
            aid = int(p.get("id"))
        except Exception:
            continue
        art = article_map.get(aid)
        ticker = re.sub(r"[^A-Z.\-]", "", str(p.get("ticker", "")).upper())
        if not art or not ticker or ticker in used_tickers:
            continue

        sec = "tech" if p.get("sector") == "tech" else "other"
        item = {
            "ticker": ticker,
            "sector": sec,
            "sub_sector": str(p.get("sub_sector") or ("科技AI" if sec == "tech" else "综合")).strip()[:6],
            "en_title": art["title"],
            "source_name": art["source"],
            "source_url": art["link"],
            "rss_summary": art["summary"],
        }
        if sec == "tech" and len(tech_list) < 10:
            tech_list.append(item)
            used_tickers.add(ticker)
        elif sec == "other" and len(other_list) < 5:
            other_list.append(item)
            used_tickers.add(ticker)

    return tech_list + other_list


def get_upcoming_earnings_alert(tk, fast_info, today_pt):
    candidates = []
    try:
        cal = tk.calendar
        if isinstance(cal, dict):
            ed_list = cal.get("Earnings Date") or []
            if not isinstance(ed_list, (list, tuple)):
                ed_list = [ed_list]
            for d in ed_list:
                if isinstance(d, datetime):
                    candidates.append(d.date())
                elif isinstance(d, date):
                    candidates.append(d)
    except Exception:
        pass

    for ts_key in ("earningsTimestampStart", "earningsTimestamp"):
        ts = fast_info.get(ts_key)
        if isinstance(ts, (int, float)) and ts > 0:
            try:
                candidates.append(datetime.fromtimestamp(ts, tz=ZoneInfo("America/New_York")).date())
            except Exception:
                pass

    future_days = sorted([(d - today_pt).days for d in candidates if (d - today_pt).days >= 0])
    if future_days:
        days = future_days[0]
        target_d = today_pt.fromordinal(today_pt.toordinal() + days).strftime("%m/%d")
        if days == 0:
            return "⚠️ 今日发财报 · 极高波动慎赌", 0
        if days == 1:
            return f"⚠️ 明日发财报 ({target_d}) · 新手慎赌", 1
        if days <= 7:
            return f"⚠️ {days}天后发财报 ({target_d}) · 新手慎赌", days
    return "", None


def get_stock_metrics(ticker, today_pt):
    info_out = {
        "name": ticker,
        "price": "N/A",
        "day_change": "0.0%",
        "is_up": True,
        "gain_20d": "N/A",
        "gain_20d_num": 0.0,
        "pe": "暂无/亏损",
        "high_52w": "N/A",
        "low_52w": "N/A",
        "from_high_pct": "N/A",
        "pos_52w_pct": 50,
        "range_label": "位置未知",
        "earnings_alert": "",
        "earnings_days": None,
    }
    try:
        tk = yf.Ticker(ticker)
        hist = tk.history(period="1y")
        if len(hist) >= 2:
            last_close = float(hist["Close"].iloc[-1])
            prev_close = float(hist["Close"].iloc[-2])
            base_20d = float(hist["Close"].iloc[-21]) if len(hist) >= 21 else float(hist["Close"].iloc[0])
            day_pct = (last_close - prev_close) / prev_close * 100
            m_pct = (last_close - base_20d) / base_20d * 100

            high_52 = float(hist["High"].max())
            low_52 = float(hist["Low"].min())
            from_high = (last_close - high_52) / high_52 * 100 if high_52 > 0 else 0.0
            pos_pct = int(round((last_close - low_52) / (high_52 - low_52) * 100)) if high_52 > low_52 else 50
            pos_pct = max(0, min(100, pos_pct))

            if from_high >= -8:
                r_label = "高位山顶区"
            elif from_high >= -25:
                r_label = "中位半山腰"
            else:
                r_label = "年内低位区"

            info_out.update({
                "price": f"${last_close:.2f}",
                "day_change": f"{day_pct:+.2f}%",
                "is_up": day_pct >= 0,
                "gain_20d": f"{m_pct:+.1f}%",
                "gain_20d_num": round(m_pct, 1),
                "high_52w": f"${high_52:.2f}",
                "low_52w": f"${low_52:.2f}",
                "from_high_pct": f"{from_high:+.1f}%",
                "pos_52w_pct": pos_pct,
                "range_label": r_label,
            })

        fast_info = tk.info or {}
        info_out["name"] = fast_info.get("shortName") or ticker
        f_pe = fast_info.get("forwardPE") or fast_info.get("trailingPE")
        if f_pe and isinstance(f_pe, (int, float)) and f_pe > 0:
            info_out["pe"] = f"{f_pe:.1f}x"

        alert_str, e_days = get_upcoming_earnings_alert(tk, fast_info, today_pt)
        info_out["earnings_alert"] = alert_str
        info_out["earnings_days"] = e_days
    except Exception as e:
        print(f"yfinance warning ({ticker}):", e)
    return info_out


def build_full_reports(client, picked_list, today_pt):
    enriched = []
    for p in picked_list:
        print(f"正在拉取行情与英文原文: {p['ticker']} ({p['source_name']}) ...")
        metrics = get_stock_metrics(p["ticker"], today_pt)
        excerpt = fetch_article_excerpt(p["source_url"], p["rss_summary"])
        enriched.append({**p, **metrics, "article_excerpt": excerpt})

    ai_reports = {}
    batch_size = 5
    for idx in range(0, len(enriched), batch_size):
        batch = enriched[idx:idx + batch_size]
        prompt = f"""你是美股“反追高独立风控官”兼资深财经编译，面向美股新手。
请根据以下美股的【英文原报道节选】与【真实客观行情数据】，忠实翻译英文原报道核心内容，并生成客观泼冷水排雷报告。

风控硬性规则：
1. 若近20日涨幅超过 +18%、或处于“高位山顶区”且市盈率极高/亏损，必须亮黄灯或红灯提醒严禁追高；
2. 若 earnings_alert 不为空（7天内即将发财报），必须在风险提示里专门警告“财报前夕切忌盲目赌业绩”。

输入数据：
{json.dumps(batch, ensure_ascii=False)}

请输出严格 JSON 数组（与输入股票一一对应），每项必须包含以下字段：
- "ticker": 股票代码
- "tag": 4~6字定性标签（如 "硬核业绩催化" / "山顶过热预警" / "财报前夕高危"）
- "tag_level": "green" 或 "amber" 或 "red"
- "headline": 中文新闻标题（24字内，准确客观）
- "cn_push_digest": 供手机通知直接阅读的【AI中文浓缩译文】（55~75字，忠实翻译英文报道里的核心事实、关键数字或机构结论，不要空话）
- "cn_translation": 供网页阅读的【英文原报道 AI 中文精译】（180~260字，分2段，用换行符 \\n\\n 分隔，完整忠实还原英文原文的事件背景、核心数据、涉及机构及各方表态）
- "takeaway": 一句话大白话点透本质（22字内）
- "dehydrated": "【脱水真相】..."（60字左右，区分真业绩改善还是纯情绪炒作）
- "verdict": 结论徽章（如 "🟢 基本面扎实 · 等回调" / "🟡 短期过热 · 忌追高" / "🔴 高危博弈 · 建议回避"）
- "risk_temp": 追高水温（如 "低 · 估值位置温和" / "偏高 · 位于山顶区" / "极高 · 临近财报易双杀"）
- "cold_water": 包含 3 条具体反方风险的字符串数组（专门给新手泼冷水挑刺）
- "action_title": 理性应对策略标题（18字内）
- "action_desc": 给新手的操作纪律建议（50字左右，不构成直接买卖指令）
- "wait_target": 建议冷静观察的条件（15字内，如 "等财报落地企稳再看"）
"""
        raw_chunk = ensure_list(generate_json_with_fallback(client, prompt))
        for r in raw_chunk:
            if isinstance(r, dict) and r.get("ticker"):
                ai_reports[str(r["ticker"]).upper()] = r

    final_items = []
    for item in enriched:
        r = ai_reports.get(item["ticker"], {})
        final_items.append({
            "ticker": item["ticker"],
            "name": item["name"],
            "sector": item["sector"],
            "sub_sector": item["sub_sector"],
            "source_name": item["source_name"],
            "source_url": item["source_url"],
            "en_title": item["en_title"],
            "price": item["price"],
            "day_change": item["day_change"],
            "is_up": item["is_up"],
            "gain_20d": item["gain_20d"],
            "pe": item["pe"],
            "high_52w": item["high_52w"],
            "low_52w": item["low_52w"],
            "from_high_pct": item["from_high_pct"],
            "pos_52w_pct": item["pos_52w_pct"],
            "range_label": item["range_label"],
            "earnings_alert": item["earnings_alert"],
            "tag": r.get("tag", "重点跟踪"),
            "tag_level": r.get("tag_level", "amber"),
            "headline": r.get("headline", item["en_title"][:28]),
            "cn_push_digest": r.get("cn_push_digest", item["rss_summary"][:80] or item["en_title"]),
            "cn_translation": r.get("cn_translation", item["rss_summary"] or item["en_title"]),
            "takeaway": r.get("takeaway", "先看位置与估值，拒绝盲目追涨"),
            "dehydrated": r.get("dehydrated", "【脱水真相】请结合实际业绩兑现能力与当前股价所处位置理性看待。"),
            "verdict": r.get("verdict", "🟡 保持冷静观察"),
            "risk_temp": r.get("risk_temp", "中等"),
            "cold_water": r.get("cold_water", ["留意短期获利盘回吐风险", "关注后续财报实际兑现情况", "严控仓位避免情绪化追高"]),
            "action_title": r.get("action_title", "先观察不抢买"),
            "action_desc": r.get("action_desc", "好新闻不等于好买点，建议结合52周位置与回调企稳情况冷静判断。"),
            "wait_target": r.get("wait_target", "等情绪降温回踩企稳"),
        })
    return final_items


def format_bark_item_md(idx, it):
    prefix = f"[{it['sub_sector']}] " if it["sector"] == "other" else ""
    earn_tag = f" {it['earnings_alert'].split(' · ')[0]}" if it.get("earnings_alert") else ""
    verdict_short = it["verdict"].split("·")[0].strip()
    detail_url = f"{PAGE_URL}#{it['ticker']}"
    return (
        f"**{idx}. {prefix}{it['ticker']}** (`20日 {it['gain_20d']}` | `距高点 {it['from_high_pct']}`) {verdict_short}{earn_tag}\n"
        f"{it['cn_push_digest']}\n"
        f"👉 [🇺🇸 {it['source_name']}原文]({it['source_url']}) ｜ [🇨🇳 全文译文&排雷]({detail_url})"
    )


def send_bark_chunks(endpoint, base_title, subtitle, sector_items):
    if not sector_items:
        return
    blocks = [format_bark_item_md(i + 1, it) for i, it in enumerate(sector_items)]

    # 自动按字节安全分包，防止超过苹果 APNs 4KB 上限导致漏推
    chunks = []
    cur = []
    cur_bytes = 0
    for b in blocks:
        b_len = len(b.encode("utf-8"))
        if cur and (cur_bytes + b_len > 2600 or len(cur) >= 5):
            chunks.append(cur)
            cur = [b]
            cur_bytes = b_len
        else:
            cur.append(b)
            cur_bytes += b_len
    if cur:
        chunks.append(cur)

    for c_idx, chunk in enumerate(chunks):
        suffix = f" ({c_idx + 1}/{len(chunks)})" if len(chunks) > 1 else f"（共 {len(sector_items)} 只）"
        md_body = "\n\n".join(chunk)
        resp = requests.post(endpoint, json={
            "title": f"{base_title}{suffix}",
            "subtitle": subtitle,
            "markdown": md_body,
            "group": "美股脱水排雷",
            "level": "timeSensitive",
            "url": PAGE_URL,
            "isArchive": "1"
        }, timeout=15)
        print(f"Bark 推送 [{base_title}{suffix}]:", resp.text)
        time.sleep(1)


def send_iphone_bark(market, items):
    endpoint = extract_bark_endpoint(BARK_RAW)
    if not endpoint:
        print("未配置 BARK_KEY，跳过 iPhone 推送")
        return

    tech_items = [i for i in items if i["sector"] == "tech"]
    other_items = [i for i in items if i["sector"] != "tech"]
    subtitle = market.get("push_line", "")

    send_bark_chunks(endpoint, "💻 冷静早报·科技板块", subtitle, tech_items)
    send_bark_chunks(endpoint, "🧭 冷静早报·其他板块", subtitle, other_items)


def main():
    tz_pt = ZoneInfo("America/Los_Angeles")
    now_dt = datetime.now(tz_pt)
    now_pt = now_dt.strftime("%Y-%m-%d %H:%M PT")
    today_pt = now_dt.date()

    client = genai.Client(api_key=GEMINI_API_KEY)

    print("正在获取大盘与恐慌温度计 (SPY / QQQ / VIX) ...")
    market = get_market_thermometer()

    articles = fetch_raw_news()
    print(f"抓取到 {len(articles)} 条一手美股资讯")

    picked = select_news_by_sector(client, articles)
    tech_cnt = sum(1 for x in picked if x["sector"] == "tech")
    other_cnt = sum(1 for x in picked if x["sector"] != "tech")
    print(f"AI 动态精选完成：科技板块 {tech_cnt} 条，其他板块 {other_cnt} 条")

    items = build_full_reports(client, picked, today_pt)

    payload = {
        "updated_at": now_pt,
        "market": market,
        "items": items
    }
    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print("data.json 已更新")

    send_iphone_bark(market, items)


if __name__ == "__main__":
    main()
