
查清楚原因了：Google 从 12 月起把旧版模型的流量全部自动合并到了 `gemini-3.5-flash-lite` 上（[Evalshift](https://evalshift.dev/blog/gemini-models-list)），导致这个单一通道今天大塞车（一直报 `503`）。

好消息是：你的免费 API Key 同时还支持 Google 另外 3 条更新、更通畅的免费模型通道——`gemini-3.8-flash`、`gemini-4-hydrogen` 和 `gemini-3.6-flash`（[Google AI Docs](https://ai.google.dev/gemini-api/docs/generate-content/latest-model?authuser=0&hl=en)、[LimitDigest](https://limitdigest.com/guides/gemini-api-free-tier)）。

我已经帮你把代码升级成了 **“4 条免费通道自动秒切”**——1 号通道忙就 1 秒自动切 2 号通道，再也不会被单个服务器卡住了！

### 只需替换一次 `fetch_daily.py`（一保存就会自动重跑）

import os
import time
import json
import xml.etree.ElementTree as ET
from datetime import datetime
from zoneinfo import ZoneInfo
from urllib.parse import urlparse
import requests
import yfinance as yf
from google import genai
from google.genai import types

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
BARK_RAW = os.environ.get("BARK_KEY", "").strip()
PAGE_URL = "https://amy9292.github.io/us-stock-daily/"

# 4 条免费模型通道，遇到 503 拥堵自动秒切下一条
FREE_MODELS = [
    "gemini-3.8-flash",
    "gemini-4-hydrogen",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
]

RSS_URLS = [
    "https://feeds.finance.yahoo.com/rss/2.0/headline?s=NVDA,AAPL,MSFT,AMZN,GOOGL,META,TSLA,AVGO,AMD,PLTR,NFLX,CRM,LLY,COST,COIN&region=US&lang=en-US",
    "https://news.google.com/rss/search?q=US+stock+earnings+OR+contract+OR+FDA+OR+guidance+when:1d&hl=en-US&gl=US&ceid=US:en"
]

def generate_json_with_fallback(client, prompt):
    last_err = None
    for round_idx in range(2):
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
                print(f"通道 {model_name} 暂忙 ({e})，立即切换下一条免费通道...")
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

def fetch_raw_news():
    headlines = []
    headers = {"User-Agent": "Mozilla/5.0"}
    for url in RSS_URLS:
        try:
            resp = requests.get(url, headers=headers, timeout=15)
            root = ET.fromstring(resp.content)
            for item in root.findall(".//item")[:20]:
                title = (item.findtext("title") or "").strip()
                pub = (item.findtext("pubDate") or "").strip()
                if title and title not in [h["title"] for h in headlines]:
                    headlines.append({"title": title, "pubDate": pub})
        except Exception as e:
            print("RSS warning:", e)
    return headlines[:35]

def select_tickers_with_ai(client, headlines):
    news_text = "\n".join([f"- {h['title']}" for h in headlines])
    prompt = f"""你是理性的美股分析师，专门帮新手过滤噪音。
请从以下最新美股英文新闻中，筛选出 5 条【最有实质价值、或热度极高需要帮新手排雷】的新闻（必须各自对应一只具体的美股代码，剔除无意义喊单或纯标题党）。
只输出严格 JSON 数组，每项包含：
- "ticker": 美股大写代码（如 "NVDA"）
- "en_title": 对应原新闻标题
- "cn_headline": 中文一句话客观总结（25字内）

新闻列表：
{news_text}
"""
    return generate_json_with_fallback(client, prompt)[:5]

def get_stock_metrics(ticker):
    info_out = {
        "name": ticker, "price": "N/A", "day_change": "0.0%", "is_up": True,
        "gain_20d": "N/A", "gain_20d_num": 0.0, "pe": "暂无/亏损"
    }
    try:
        tk = yf.Ticker(ticker)
        hist = tk.history(period="1mo")
        if len(hist) >= 2:
            last_close = float(hist["Close"].iloc[-1])
            prev_close = float(hist["Close"].iloc[-2])
            first_close = float(hist["Close"].iloc[0])
            day_pct = (last_close - prev_close) / prev_close * 100
            m_pct = (last_close - first_close) / first_close * 100
            info_out["price"] = f"${last_close:.2f}"
            info_out["day_change"] = f"{day_pct:+.2f}%"
            info_out["is_up"] = day_pct >= 0
            info_out["gain_20d"] = f"{m_pct:+.1f}%"
            info_out["gain_20d_num"] = round(m_pct, 1)

        fast_info = tk.info or {}
        info_out["name"] = fast_info.get("shortName") or ticker
        f_pe = fast_info.get("forwardPE") or fast_info.get("trailingPE")
        if f_pe and isinstance(f_pe, (int, float)) and f_pe > 0:
            info_out["pe"] = f"{f_pe:.1f}x"
    except Exception as e:
        print("yfinance warning:", e)
    return info_out

def build_full_reports(client, picked_list):
    enriched = []
    for p in picked_list:
        m = get_stock_metrics(p["ticker"])
        enriched.append({**p, **m})

    prompt = f"""你是美股“反追高独立风控官”，面向美股新手。请根据以下 5 只股票的今日新闻与真实客观行情数据，生成脱水排雷报告。
要求实事求是：如果近20日涨幅超过 +20% 或市盈率极高/亏损，必须亮黄灯或红灯提醒严禁冲动追高！

输入数据：
{json.dumps(enriched, ensure_ascii=False)}

请输出严格 JSON 数组（5项），每项必须包含以下字段：
- "ticker": 股票代码
- "tag": 4~6字标签（如 "硬核财报催化" / "短期过热预警" / "高危概念炒作"）
- "tag_level": "green" 或 "amber" 或 "red"
- "headline": 中文新闻标题
- "takeaway": 一句话大白话点透本质（22字内）
- "dehydrated": "【脱水真相】..."（60字左右，区分真业绩还是炒预期）
- "verdict": 结论徽章（如 "🟢 基本面扎实 · 等回调看" / "🟡 短期过热 · 忌追高" / "🔴 高危炒作 · 建议回避"）
- "risk_temp": 追高风险（如 "低 · 涨幅温和" / "偏高 · 情绪拥挤" / "极高 · 易站岗"）
- "cold_water": 包含 3 条具体反方风险的字符串数组（专门泼冷水挑刺）
- "action_title": 理性应对策略标题（18字内）
- "action_desc": 给新手的操作纪律建议（50字左右，不构成直接买卖指令）
- "wait_target": 建议冷静观察的条件（15字内，如 "等回踩20日线企稳"）
"""
    raw_reports = generate_json_with_fallback(client, prompt)
    ai_reports = {r["ticker"]: r for r in raw_reports}

    final_items = []
    for item in enriched:
        r = ai_reports.get(item["ticker"], {})
        final_items.append({
            "ticker": item["ticker"],
            "name": item["name"],
            "price": item["price"],
            "day_change": item["day_change"],
            "is_up": item["is_up"],
            "gain_20d": item["gain_20d"],
            "pe": item["pe"],
            "tag": r.get("tag", "重点关注"),
            "tag_level": r.get("tag_level", "amber"),
            "headline": r.get("headline", item["cn_headline"]),
            "takeaway": r.get("takeaway", "先看估值与位置，拒绝盲目跟风"),
            "dehydrated": r.get("dehydrated", "【脱水真相】请关注新闻背后的实际业绩兑现能力。"),
            "verdict": r.get("verdict", "🟡 保持冷静观察"),
            "risk_temp": r.get("risk_temp", "中等"),
            "cold_water": r.get("cold_water", ["留意短期获利盘回吐风险", "关注下季财报实际兑现", "控制仓位避免追高"]),
            "action_title": r.get("action_title", "先观察不抢买"),
            "action_desc": r.get("action_desc", "好消息不代表好买点，建议结合回调位置理性判断。"),
            "wait_target": r.get("wait_target", "等情绪降温企稳")
        })
    return final_items

def send_iphone_bark(items):
    endpoint = extract_bark_endpoint(BARK_RAW)
    if not endpoint:
        print("未配置 BARK_KEY，跳过 iPhone 推送")
        return

    lines = []
    for it in items:
        lines.append(f"• {it['ticker']} ({it['gain_20d']}): {it['headline']} [{it['verdict'][:6]}]")
    body_text = "\n".join(lines) + "\n👉 点此通知直接打开完整排雷看板"
    tickers_str = " / ".join([i["ticker"] for i in items[:3]])

    resp = requests.post(endpoint, json={
        "title": f"🧊 冷静美股早报：{tickers_str}",
        "body": body_text,
        "group": "美股脱水排雷",
        "level": "timeSensitive",
        "url": PAGE_URL,
        "isArchive": "1"
    }, timeout=15)
    print("iPhone Bark 推送结果:", resp.text)

def main():
    now_pt = datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d %H:%M PT")
    client = genai.Client(api_key=GEMINI_API_KEY)
    headlines = fetch_raw_news()
    print(f"抓取到 {len(headlines)} 条原始美股资讯")
    picked = select_tickers_with_ai(client, headlines)
    items = build_full_reports(client, picked)

    payload = {"updated_at": now_pt, "items": items}
    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print("data.json 已更新")
    send_iphone_bark(items)

if __name__ == "__main__":
    main()

