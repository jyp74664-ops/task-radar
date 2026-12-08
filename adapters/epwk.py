# -*- coding: utf-8 -*-
"""一品威客适配器：任务列表页为服务端渲染静态 HTML，HTTP+bs4 直解，无需浏览器"""
import re
import urllib.request
from bs4 import BeautifulSoup

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                     "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"}
BASE = "https://task.epwk.com/"

# 界面类目 → 一品威客类目路径
CATEGORY_PATHS = {
    "全部": "",
    "设计": "sj/",
    "策划": "yinxiao/",
    "写作": "copy/",
    "翻译": "fixture/translated/",
    "视频": "shipin/",
    "其他": "fixture/",
}


def _people(s):
    m = re.search(r"(\d+)", s or "")
    return int(m.group(1)) if m else None


def fetch_detail(task_id):
    """按需拉任务详情页（静态可访问）：需求描述正文/服务商要求/截稿时间。
    平台登录墙外的公开部分；返回 dict，失败返回 {}"""
    url = f"{BASE}{task_id}/"
    try:
        html = urllib.request.urlopen(
            urllib.request.Request(url, headers=UA), timeout=20
        ).read().decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {"http404": True}  # 任务页被平台删了 = 僵尸挂单
        print(f"[epwk] 详情{task_id}抓取失败: {e}")
        return {}
    except Exception as e:
        print(f"[epwk] 详情{task_id}抓取失败: {e}")
        return {}
    soup = BeautifulSoup(html, "lxml")
    text = soup.get_text("\n", strip=True)
    # 软404：页面 200 但明写任务不可查看 = 死单（如 "Opps..无法查看当前任务"）
    if "无法查看当前任务" in text or "任务不存在" in text:
        return {"http404": True}
    m = re.search(r"需求描述[:：]?\s*(.+?)(?:\n(?:备注[:：]|登录查看详细需求描述|任务流程)|$)", text, re.S)
    desc = m.group(1).strip() if m else ""
    m2 = re.search(r"服务商要求[:：]?\s*([^\n]{1,80})", text)
    provider = m2.group(1).strip() if m2 else ""
    # 页内"截稿时间"常来自推荐位卡片（挂旧任务）；主任务仅部分任务类型有。
    # 用嵌入 JSON 的推荐位 end_time 集合过滤掉推荐位日期，取首个非推荐位的
    rec_ends = set(re.findall(r'end_time:"(\d{4}-\d{2}-\d{2})"', html))
    deadline = ""
    for m3 in re.finditer(r"截稿时间[:：]?\s*(\d{4}-\d{2}-\d{2})", text):
        if m3.group(1) not in rec_ends:
            deadline = m3.group(1)
            break
    if provider:
        desc = f"【服务商要求：{provider}】\n" + desc
    return {"desc": desc, "deadline": deadline}


def fetch_epwk(pages=1, category=None, **_kw):
    """抓一品威客任务列表。category 传界面类目名（见 CATEGORY_PATHS）。
    返回 raw 任务列表：title/budget/bid_count/status_label/remain_text/url 等"""
    path = CATEGORY_PATHS.get(category or "全部", "")
    out = []
    for p in range(max(1, pages)):
        url = BASE + path + (f"?page={p + 1}" if p else "")
        try:
            html = urllib.request.urlopen(
                urllib.request.Request(url, headers=UA), timeout=20
            ).read().decode("utf-8", "ignore")
        except Exception as e:
            print(f"[epwk] 第{p + 1}页抓取失败: {e}")
            break
        soup = BeautifulSoup(html, "lxml")
        blocks = soup.select("div.itemblock")
        if not blocks:
            break
        for b in blocks:
            a = b.select_one(".title a")
            if not a:
                continue
            href = a.get("href", "")
            tid = re.search(r"(\d+)/?$", href)
            browser = b.select_one(".cntBtom .browser")
            spans = browser.select("span") if browser else []
            views = _people(spans[0].get_text()) if spans else None        # 浏览量
            bids = _people(spans[1].get_text()) if len(spans) > 1 else None  # 投标人数
            price = b.select_one(".right .price")
            status = b.select_one(".right .status")
            status_text = status.get_text(strip=True) if status else ""
            m = re.search(r"剩余\s*([\d天小时]+)", b.get_text(" ", strip=True))
            model = b.select_one(".cntBtom .modelName")
            out.append({
                "platform_id": tid.group(1) if tid else None,
                "title": a.get_text(strip=True),
                "desc": "",
                "budget": price.get_text(strip=True) if price else "",
                "category": model.get_text(strip=True) if model else "",
                "tags": [status_text] if status_text else [],
                "url": href,
                "bid_count": bids,
                "view_count": views,
                "status_label": status_text,
                "remain_text": m.group(1) if m else "",
            })
        if len(blocks) < 5:
            break
    return out