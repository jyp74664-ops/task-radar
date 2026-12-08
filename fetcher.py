# -*- coding: utf-8 -*-
"""任务雷达 - 抓取模块：playwright 驱动系统 Edge 无头浏览器抓八戒兼职微任务大厅"""
import sys, json, argparse

HALL_URL = "https://jianzhi.zbj.com/parttime/hall"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0")

EXTRACT_JS = """
() => Array.from(document.querySelectorAll('.demand-card')).map(c => ({
  category: (c.querySelector('.demand-type')?.textContent || '').trim(),
  title: (c.querySelector('h3')?.textContent || '').trim(),
  desc: (c.querySelector('.demand-desc')?.textContent || '').trim(),
  tags: Array.from(c.querySelectorAll('.demand-tags span')).map(s => s.textContent.trim()),
  budget: (c.querySelector('.demand-footer strong')?.textContent || '').trim()
}))
"""

SORTS = ["推荐", "最新", "最热"]
CATEGORIES = ["全部", "设计", "策划", "写作", "翻译", "视频", "其他"]


class FetchError(Exception):
    pass


def _build_id_map(bodies):
    """从 getDemandList 响应构建 标题->(平台ID, 状态) 映射"""
    import json as _json
    m = {}
    for body in bodies:
        try:
            data = _json.loads(body)
        except Exception:
            continue
        for it in data.get("data") or []:
            title = (it.get("taskTitle") or "").strip()
            if title:
                # 详情链接用 taskInfoId 拼（接口 id 是另一个字段，拼不出链接）
                tid = it.get("taskInfoId") or it.get("sourceTaskId")
                url = f"https://task.zbj.com/speed/parttime/{tid}" if tid else \
                    (it.get("encodeH5Url") or it.get("encodeUrl") or "")
                m[title] = (str(it.get("id") or ""), it.get("taskStatus"), url)
    return m


def _click_text_button(page, container_selector, text, timeout=8000):
    """在指定容器里按文字点按钮"""
    btn = page.locator(f"{container_selector} button", has_text=text).first
    btn.click(timeout=timeout)


def _wait_cards(page, timeout=20000):
    """等任务卡片真正渲染出来"""
    try:
        page.wait_for_selector(".demand-card h3", timeout=timeout)
        return True
    except Exception:
        return False


def _click_and_wait(page, container_selector, text, wait_ms=3000):
    """点按钮后等列表重新加载完成"""
    btn = page.locator(f"{container_selector} button", has_text=text).first
    btn.click(timeout=8000)
    page.wait_for_timeout(wait_ms)
    _wait_cards(page, timeout=15000)
    page.wait_for_timeout(1000)


def fetch_pages(pages=3, sort="最新", category=None, headless=True, slow_mo=0):
    """抓取微任务大厅若干页，返回原始任务 dict 列表"""
    if sort not in SORTS:
        sort = "最新"
    from playwright.sync_api import sync_playwright

    all_tasks = []
    api_bodies = []

    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(channel="msedge", headless=headless, slow_mo=slow_mo)
        except Exception:
            # 没装 Edge 的机器回落到 playwright 自带 chromium（README 有安装命令）
            try:
                browser = p.chromium.launch(headless=headless, slow_mo=slow_mo)
            except Exception as e:
                raise FetchError(f"无法启动浏览器（需系统已装 Edge，或执行 playwright install chromium）：{e}")
        ctx = browser.new_context(user_agent=UA, viewport={"width": 1440, "height": 900})
        page = ctx.new_page()

        def on_response(resp):
            if "getDemandList" in resp.url:
                try:
                    api_bodies.append(resp.text())
                except Exception:
                    pass

        page.on("response", on_response)
        try:
            # 打开页面，最多重试 3 次
            last_err = None
            for attempt in range(3):
                try:
                    page.goto(HALL_URL, wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_selector("text=个任务", timeout=25000)
                    break
                except Exception as e:
                    last_err = e
                    page.wait_for_timeout(2000)
            else:
                raise FetchError(f"任务列表加载失败（重试3次）：{last_err}")
            if not _wait_cards(page, timeout=15000):
                raise FetchError("页面打开了但任务卡片没渲染出来（可能触发风控）")
            page.wait_for_timeout(1000)

            # 切排序
            if sort != "推荐":
                try:
                    _click_and_wait(page, '[aria-label="任务排序"]', sort)
                except Exception:
                    pass  # 切不了就用默认推荐

            # 切类目
            if category and category != "全部":
                if category not in CATEGORIES:
                    raise FetchError(f"类目 {category} 不存在，可选：{'/'.join(CATEGORIES)}")
                try:
                    _click_and_wait(page, '[aria-label="需求类目"]', category)
                except Exception:
                    raise FetchError(f"类目切换失败：{category}")

            try:
                total_text = page.locator('[role="status"]').first.inner_text(timeout=5000)
                print(f"[fetch] 列表信息: {total_text.strip()}")
            except Exception:
                pass

            for i in range(pages):
                if not _wait_cards(page, timeout=15000):
                    print(f"[fetch] 第 {i+1} 页卡片没加载出来，跳过")
                    break
                cards = page.eval_on_selector_all(".demand-card", EXTRACT_JS)
                cards = [c for c in cards if c.get("title")]
                # 用接口数据补真任务ID（精确去重用）；只认当前页（最后一个响应）
                id_map = _build_id_map(api_bodies[-1:] )
                for c in cards:
                    hit = id_map.get(c["title"])
                    if hit:
                        c["platform_id"] = hit[0]
                        c["task_status"] = hit[1]
                        if hit[2]:
                            c["url"] = hit[2]
                all_tasks.extend(cards)
                print(f"[fetch] 第 {i+1}/{pages} 页抓到 {len(cards)} 条")
                if i == pages - 1:
                    break
                # 翻页
                try:
                    next_btn = page.locator('.pagination button:not([disabled])', has_text="下一页").first
                    if next_btn.count() == 0 or next_btn.is_disabled():
                        print("[fetch] 没有下一页了，提前结束")
                        break
                    next_btn.click()
                    page.wait_for_timeout(1500)
                    if not _wait_cards(page, timeout=15000):
                        print("[fetch] 翻页后卡片没加载出来，停止")
                        break
                    page.wait_for_timeout(800)
                except Exception as e:
                    print(f"[fetch] 翻页失败，停在当前页: {e}")
                    break
        finally:
            browser.close()

    if not all_tasks:
        raise FetchError("一条任务都没抓到")
    return all_tasks


def fetch_detail_zbj(url):
    """拉猪八戒移动端详情页（m.zbj.com/xq/ 静态可访问）公开部分：
    需求描述全文 / 期望完成日期 / 参与服务商人数（=多少人接了单）/ 所在地"""
    import re as _re
    import urllib.request as _ur
    from bs4 import BeautifulSoup as _BS
    if not url:
        return {}
    u = url
    if u.startswith("//"):
        u = "https:" + u
    elif u.startswith("/"):
        u = "https://m.zbj.com" + u
    req = _ur.Request(u, headers={"User-Agent": UA})
    try:
        html = _ur.urlopen(req, timeout=20).read().decode("utf-8", "ignore")
    except Exception as e:
        print(f"[fetch] 八戒详情 {u} 抓取失败: {e}")
        return {}
    text = _BS(html, "lxml").get_text("\n", strip=True)
    out = {}
    m = _re.search(r"需求描述\s*\n(.+?)\n(?:允许参与人才数量|人才所在地)", text, _re.S)
    if m:
        out["desc"] = m.group(1).strip()
    m = _re.search(r"期望完成日期\s*\n(\d{4}-\d{2}-\d{2})", text)
    if m:
        out["deadline"] = m.group(1)
    m = _re.search(r"参与该需求的服务商\s*[（(](\d+)[)）]", text)
    if m:
        out["bid_count"] = int(m.group(1))
    m = _re.search(r"所在地\s*\n([^\n]{1,30})", text)
    if m:
        out["location"] = m.group(1).strip()
    return out


def main():
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
    ap = argparse.ArgumentParser(description="任务雷达抓取器")
    ap.add_argument("--pages", type=int, default=3, help="抓取页数（每页约20条）")
    ap.add_argument("--sort", default="推荐", choices=SORTS)
    ap.add_argument("--category", default=None, help="类目：" + "/".join(CATEGORIES))
    ap.add_argument("--headed", action="store_true", help="显示浏览器窗口（调试用）")
    args = ap.parse_args()

    tasks = fetch_pages(pages=args.pages, sort=args.sort, category=args.category,
                        headless=not args.headed)
    print(json.dumps({"count": len(tasks), "sample": tasks[:3]}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    try:
        main()
    except FetchError as e:
        print(f"[失败] {e}")
        sys.exit(1)