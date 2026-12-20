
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

# 分板块主流财经媒体源（CNBC 官方频道 + Yahoo 重点板块标的池）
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
        "finance.yahoo.com": "Yahoo财经",
        "reuters.com": "路透社",
        "marketwatch.com": "MarketWatch",
        "barrons.com": "巴伦周刊",
        "wsj.com": "华尔街日报",
        "bloomberg.com": "彭博",
        "apnews.com": "美联社",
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
        "vix": {"value": "N/A", "change": "0.0%", "status": "🟢 情绪平稳", "level": "green", "advice": "大盘整体平稳，主要看个股自己贵不贵"},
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
                status, level, advice = "🔴 市场恐慌", "red", "市场正在气头上、跌多涨少，有好消息也别急着冲"
            elif v_last >= 18:
                status, level, advice = "🟡 波动偏大", "amber", "大盘分歧挺大，追涨很容易挂在半空"
            else:
                status, level, advice = "🟢 情绪平稳", "green", "大盘整体平稳，主要看个股自己贵不贵、位置高不高"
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
    return fallback_summary or "（原文设有访问限制，请根据标题与导语编译）"


def select_news_by_sector(client, articles):
    lines = []
    for a in articles:
        lines.append(f"[{a['id']}] ({a['source']} | {a['hint']}) {a['title']} — {a['summary'][:140]}")
    news_block = "\n".join(lines)

    prompt = f"""你是《华尔街见闻》和《晚点 LatePost》的早报主编，负责从今日英文财经报道中挑出真正有具体事件、有看点的美股新闻（比如发财报、签大单、新产品发布、高管变动、监管调查、大行调评级等），剔除泛泛而谈的凑数评论。

请按两个板块动态挑选（看当天新闻质量决定条数，宁缺毋滥，不硬凑数，且同一只股票不要重复选）：
1. "tech"（科技与AI板块：七巨头、芯片半导体、云计算、AI软件、智能硬件等）：选 **5 到 10 条**；
2. "other"（其他重点板块：医药、消费零售、金融、能源、工业制造、航空等）：根据当天实际选 **3 到 5 条**。

只输出严格 JSON 数组，每项包含：
- "id": 新闻编号整数（必须来自下方列表真实的 [id]）
- "ticker": 最核心关联的单只美股大写代码（如 "NVDA", "LLY", "COST"）
- "sector": 只能填 "tech" 或 "other"
- "sub_sector": 2~4字行业名（如 "芯片"、"AI软件"、"医药"、"零售"、"金融"、"能源"）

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
            "sub_sector": str(p.get("sub_sector") or ("科技" if sec == "tech" else "综合")).strip()[:6],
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
            return "⚠️ 今天发财报 · 波动极大别赌", 0
        if days == 1:
            return f"⚠️ 明天发财报 ({target_d}) · 别急着赌业绩", 1
        if days <= 7:
            return f"⚠️ {days}天后发财报 ({target_d}) · 小心财报波动", days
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
                r_label = "一年高点附近"
            elif from_high >= -25:
                r_label = "半山腰位置"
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
        prompt = f"""你现在是《华尔街见闻》早报和《36氪 / 晚点 LatePost》的资深中文编辑，同时也是个说话实在、帮朋友看盘把关的老股民。
请根据输入数据里的【英文原报道节选】和【真实行情数据】，把新闻写成自然、接地气的中文财经早报，并给出实在的盘面风险提醒。

【写作铁律：彻底去掉 AI 味】
1. 说人话、用短句：像真人记者写早报一样，直接写“谁、干了什么、多少钱、为什么”，把英文长难句拆成顺口的中文，严禁欧化翻译腔。
2. 禁用 AI 套话黑名单（一个字都不许出现）：严禁使用“彰显、赋能、硬核、催化、护城河、引发广泛关注、释放积极信号、注入强劲动能、标志着、旨在、在…背景下、获利盘回吐、短期承压、切忌盲目追高、保持理性、值得持续关注”。
3. 盘面点评要接地气：别喊口号、别说教。结合这只票近20天涨跌、离一年最高点有多近、市盈率贵不贵、是不是快发财报了，像朋友聊天一样点出具体矛盾。
   - 若近20天涨幅超过 +18%，或者在“一年高点附近”且估值很贵/亏损，明确亮黄灯或红灯提醒别在这时候凑热闹；
   - 若 earnings_alert 不为空（7天内要发财报），提醒快发财报了别拿真金白银赌开奖。

【文风正反对比参考】
- ❌ 严禁写的 AI 腔：博通斩获云巨头订单，彰显其在AI领域的领先地位，引发市场关注。鉴于近期涨幅较大，需警惕获利盘回吐风险，建议新手切忌盲目追高。
- ✅ 我们要的真人早报风：
  标题：博通又拿下一家云巨头大单，明年AI芯片预计多卖100亿美元
  推送快讯：博通在电话会上透露，刚拿下第四家北美大型云厂商的定制AI芯片订单。摩根士丹利算了一笔账，这笔单子明年能多带来约100亿美元收入，顺手把目标价从210美元调高到了250美元。
  盘面大白话：单子确实够大，但博通这20天已经抢跑涨了24%，股价就在一年最高点附近晃悠。好消息出来大资金反而容易趁机卖票套现，现在冲进去容易接盘。

输入数据：
{json.dumps(batch, ensure_ascii=False)}

请输出严格 JSON 数组（与输入股票一一对应），每项必须包含以下字段：
- "ticker": 股票代码
- "tag": 3~5字接地气短标签（如 "签下大单" / "财报超预期" / "刚涨太多" / "大行砍目标价" / "快发财报"）
- "tag_level": "green" 或 "amber" 或 "red"
- "headline": 接地气的新闻标题（24字内，像36氪/华尔街见闻早报标题，有主语有具体事，别用文绉绉的词）
- "cn_push_digest": 供手机锁屏直接读的早报快讯（60~85字，两三句顺口的话把英文报道里发生了啥、关键数字或原因讲明白，只讲新闻事实，不要在结尾加投资说教）
- "cn_translation": 供网页阅读的【英文报道中文编译】（180~260字，分2段，用换行符 \\n\\n 分隔。按中文新闻稿习惯自然重写英文报道里的来龙去脉、核心数字、机构观点和人物原话，彻底去掉英文翻译腔）
- "takeaway": 一句话大白话点透这事儿对股价意味着什么（22字内）
- "dehydrated": 用实在的大白话聊透：这事到底是真能帮公司多赚钱，还是光赚个吆喝？（50~70字，不要加【脱水真相】前缀）
- "verdict": 简短盘面结论（如 "🟢 消息实在 · 等回调看" / "🟡 刚涨一大波 · 别急着追" / "🔴 位置高风险大 · 先躲开"）
- "risk_temp": 现价位置水温（如 "不高 · 还在半山腰" / "偏烫 · 就在一年高点附近" / "很烫 · 快发财报波动大"）
- "cold_water": 包含 3 条具体隐患的字符串数组（大白话写出这只票眼下最可能让人亏钱的3个具体槽点，别写万金油废话）
- "action_title": 一句实在的应对建议（16字内，如 "好消息看戏就好，别抢着买单"）
- "action_desc": 像老股民朋友一样交代两句怎么看这只票（45~60字，实在自然，不说教）
- "wait_target": 什么时候再看比较稳妥（15字内，如 "等回踩喘口气再看" / "等财报发完落地再说"）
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
            "tag": r.get("tag", "最新动态"),
            "tag_level": r.get("tag_level", "amber"),
            "headline": r.get("headline", item["en_title"][:28]),
            "cn_push_digest": r.get("cn_push_digest", item["rss_summary"][:80] or item["en_title"]),
            "cn_translation": r.get("cn_translation", item["rss_summary"] or item["en_title"]),
            "takeaway": r.get("takeaway", "先看股价在什么位置，别光听消息冲动"),
            "dehydrated": r.get("dehydrated", "先看这事儿能不能落实到下季度收入上，再对比一下现在的股价是不是已经提前涨过了。"),
            "verdict": r.get("verdict", "🟡 先观望别急"),
            "risk_temp": r.get("risk_temp", "适中"),
            "cold_water": r.get("cold_water", ["先看近20天是不是已经提前涨过一波", "留意消息落地后大资金趁机卖票", "看下季度财报能不能真兑现成收入"]),
            "action_title": r.get("action_title", "先看戏不急着下手"),
            "action_desc": r.get("action_desc", "新闻热闹的时候往往买卖点都不划算，结合它在52周里的高低位置，等情绪平复几天再看。"),
            "wait_target": r.get("wait_target", "等股价回踩站稳再看"),
        })
    return final_items


def format_bark_item_md(idx, it):
    prefix = f"[{it['sub_sector']}] " if it["sector"] == "other" else ""
    earn_line = f"\n{it['earnings_alert']}" if it.get("earnings_alert") else ""
    detail_url = f"{PAGE_URL}#{it['ticker']}"
    return (
        f"**{idx}. {prefix}{it['headline']}（{it['ticker']}）**\n"
        f"{it['cn_push_digest']}\n"
        f"`现价 {it['price']} ({it['day_change']})` · `20日 {it['gain_20d']}` · `距高点 {it['from_high_pct']}` · {it['verdict']}{earn_line}\n"
        f"[🇺🇸 {it['source_name']}原文]({it['source_url']}) ｜ [🇨🇳 详细译文&盘面分析]({detail_url})"
    )


def send_bark_chunks(endpoint, base_title, subtitle, sector_items):
    if not sector_items:
        return
    blocks = [format_bark_item_md(i + 1, it) for i, it in enumerate(sector_items)]

    # 按字节安全分包，保证不超过苹果 APNs 推送上限
    chunks = []
    cur = []
    cur_bytes = 0
    for b in blocks:
        b_len = len(b.encode("utf-8"))
        if cur and (cur_bytes + b_len > 2500 or len(cur) >= 4):
            chunks.append(cur)
            cur = [b]
            cur_bytes = b_len
        else:
            cur.append(b)
            cur_bytes += b_len
    if cur:
        chunks.append(cur)

    for c_idx, chunk in enumerate(chunks):
        suffix = f" ({c_idx + 1}/{len(chunks)})" if len(chunks) > 1 else f"（{len(sector_items)} 条）"
        md_body = "\n\n".join(chunk)
        resp = requests.post(endpoint, json={
            "title": f"{base_title}{suffix}",
            "subtitle": subtitle,
            "markdown": md_body,
            "group": "美股早报",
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

    send_bark_chunks(endpoint, "💻 美股早报·科技板块", subtitle, tech_items)
    send_bark_chunks(endpoint, "🧭 美股早报·其他板块", subtitle, other_items)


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
    print(f"早报选题完成：科技板块 {tech_cnt} 条，其他板块 {other_cnt} 条")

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
```

---


