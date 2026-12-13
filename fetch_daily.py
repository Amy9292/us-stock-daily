原因一清二楚，而且好消息是**前半段已经跑通了**（日志第一行已经显示 **`抓取到 35 条原始美股资讯`**，你的 API 密钥也完全连上了）！

报错原因只有一句话：Google 提示新注册用户的免费模型编号已经从 `gemini-2.5-flash` 升级成了 **`gemini-3.5-flash-lite`**。

只需要花 **15 秒** 把模型名字换掉，**一保存就会自动重新开跑**：

### 修复步骤：
1. 在你的 GitHub 仓库里点开 **`fetch_daily.py`**，点击右上角的 **铅笔图标（Edit this file）**。
2. 在代码编辑框里点一下，按快捷键 **`Command + F`** 搜索 `gemini-2.5-flash`（全篇一共只有 **2 处**，分别在第 49 行和第 111 行附近），把这两处都改成：
   **`gemini-3.5-flash-lite`**
   *(如果你嫌搜索麻烦，也可以直接全选删掉，把下面我已经改好的完整代码粘贴进去覆盖。)*
3. 点击右上角绿色的 **`Commit changes...`** 保存。

**保存完不用点任何运行按钮**，直接点顶部菜单的 **`Actions`** 去看——它会自动开始新一轮转圈，大约 40 秒变绿勾 ✅ 后，立刻看你的手机微信！

<details>
<summary>👉 如果不想手动改两处文字，点这里展开【已改好的完整 fetch_daily.py】直接全选覆盖</summary>

```python
import os
import json
import xml.etree.ElementTree as ET
from datetime import datetime
from zoneinfo import ZoneInfo
import requests
import yfinance as yf
from google import genai
from google.genai import types

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
PUSHPLUS_TOKEN = os.environ.get("PUSHPLUS_TOKEN", "").strip()
PAGE_URL = "https://amy9292.github.io/us-stock-daily/"
MODEL_NAME = "gemini-3.5-flash-lite"

RSS_URLS = [
    "https://feeds.finance.yahoo.com/rss/2.0/headline?s=NVDA,AAPL,MSFT,AMZN,GOOGL,META,TSLA,AVGO,AMD,PLTR,NFLX,CRM,LLY,COST,COIN&region=US&lang=en-US",
    "https://news.google.com/rss/search?q=US+stock+earnings+OR+contract+OR+FDA+OR+guidance+when:1d&hl=en-US&gl=US&ceid=US:en"
]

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
    resp = client.models.generate_content(
        model=MODEL_NAME,
        contents=prompt,
        config=types.GenerateContentConfig(response_mime_type="application/json")
    )
    return json.loads(resp.text)[:5]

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
        print(f"yfinance warning for {ticker}:", e)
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
    resp = client.models.generate_content(
        model=MODEL_NAME,
        contents=prompt,
        config=types.GenerateContentConfig(response_mime_type="application/json")
    )
    ai_reports = {r["ticker"]: r for r in json.loads(resp.text)}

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

def send_wechat(items, now_str):
    if not PUSHPLUS_TOKEN:
        print("未配置 PUSHPLUS_TOKEN，跳过微信推送")
        return
    rows = ""
    for it in items:
        rows += f"""<div style="margin-bottom:12px;padding:10px;border:1px solid #e2e8f0;border-radius:8px;">
          <b>{it['ticker']}</b> ({it['price']} / 近20日 {it['gain_20d']} / PE {it['pe']})<br/>
          <span style="color:#1e293b;">📰 {it['headline']}</span><br/>
          <span style="color:#d97706;font-size:13px;">⚖️ {it['verdict']}</span>
        </div>"""

    html_body = f"""
    <h3>🧊 今日美股脱水排雷日报</h3>
    <p style="font-size:12px;color:#64748b;">生成时间（美西）：{now_str}</p>
    {rows}
    <p style="margin-top:14px;">
      👉 <a href="{PAGE_URL}" style="display:inline-block;background:#2563eb;color:#fff;padding:10px 16px;border-radius:8px;text-decoration:none;font-weight:bold;">点击打开完整排雷看板（看 3 盆冷水）</a>
    </p>
    """
    tickers_str = " / ".join([i["ticker"] for i in items[:3]])
    resp = requests.post("https://www.pushplus.plus/send", json={
        "token": PUSHPLUS_TOKEN,
        "title": f"冷静美股早报：{tickers_str} 等 5 条脱水排雷",
        "content": html_body,
        "template": "html"
    }, timeout=15)
    print("PushPlus 推送结果:", resp.text)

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
    send_wechat(items, now_pt)

if __name__ == "__main__":
    main()
```

</details>
