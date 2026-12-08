# -*- coding: utf-8 -*-
"""任务雷达 - 主程序：本地网页服务（零第三方依赖，Python 自带 http.server）"""
import os, sys, json, threading, webbrowser, re
from datetime import datetime
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

import core
from core import load_tasks, save_tasks, merge_tasks, new_task
import fetcher
from fetcher import fetch_pages, FetchError

STATIC_DIR = os.path.join(BASE_DIR, "static")
PORT_DEFAULT = 8765

_lock = threading.Lock()
_fetch_state = {"running": False, "message": ""}
_detail_state = {"running": False, "done": 0, "total": 0}

# 定时抓取配置（服务端跑，页面关着也照抓；持久化到 data/schedule.json）
SCHED_FILE = os.path.join(BASE_DIR, "data", "schedule.json")
_sched = {"minutes": 0, "platform": "zbj", "pages": 3, "sort": "推荐",
          "category": None, "next_ts": 0.0}


def _load_sched():
    try:
        with open(SCHED_FILE, encoding="utf-8") as f:
            _sched.update(json.load(f))
    except Exception:
        pass


def _save_sched():
    try:
        os.makedirs(os.path.dirname(SCHED_FILE), exist_ok=True)
        with open(SCHED_FILE, "w", encoding="utf-8") as f:
            json.dump(_sched, f, ensure_ascii=False)
    except Exception as e:
        print(f"[sched] 保存失败: {e}")


def sched_loop():
    import time as _t
    _t.sleep(5)
    while True:
        _t.sleep(5)
        m = _sched.get("minutes", 0)
        if m <= 0 or _fetch_state["running"]:
            continue
        now = _t.time()
        if now >= _sched.get("next_ts", 0):
            _sched["next_ts"] = now + m * 60
            _save_sched()
            print(f"[sched] 定时抓取触发（每 {m} 分钟）")
            do_fetch(_sched.get("pages", 3), _sched.get("sort", "推荐"),
                     _sched.get("category"), _sched.get("platform", "zbj"))


PLATFORM_SOURCES = {"zbj": "八戒兼职微任务", "epwk": "一品威客"}


def _is_dead_verdict(t):
    """判决档"没戏"：dead404 > expired > 状态(工作中/待验收/已关闭)，与前端 verdictKey 同口径"""
    if t.get("dead404"):
        return True
    if t.get("expired"):
        return False
    return (t.get("status_label") or "") in ("工作中", "待验收", "已关闭")


def do_fetch(pages, sort, category, platform="zbj"):
    """执行抓取并入库（带状态锁，防止并发抓）"""
    with _lock:
        if _fetch_state["running"]:
            return {"ok": False, "msg": "已有一个抓取在跑，等它结束"}
        _fetch_state["running"] = True
        _fetch_state["message"] = "抓取中…"
    try:
        if platform == "epwk":
            from adapters.epwk import fetch_epwk
            raw_list = fetch_epwk(pages=pages, category=category)
        else:
            raw_list = fetch_pages(pages=pages, sort=sort, category=category)
        tasks = [new_task(r, source=PLATFORM_SOURCES.get(platform, "八戒兼职微任务")) for r in raw_list]
        with _lock:
            existing = load_tasks()
            keys = {t["key"] for t in tasks}
            merged, added, dup = merge_tasks(existing, tasks)
            for x in merged:
                x["is_new"] = x.get("key") in keys  # 本轮抓到的挂火焰
            save_tasks(merged)
        msg = f"抓取完成：抓回 {len(raw_list)} 条，新增 {added} 条，去重 {dup} 条，库内共 {len(merged)} 条"
        # 一品威客：列表不带描述，入库后自动补详情（节流+上限，不打疼平台）
        if platform == "epwk":
            import time as _t
            import random as _r
            from adapters.epwk import fetch_detail
            from core import scam_scan
            with _lock:
                todo = [x for x in merged
                        if x.get("platform_id") and len(x.get("desc") or "") < 30][:40]
            for x in todo:
                d = fetch_detail(x["platform_id"])
                _t.sleep(_r.uniform(0.2, 1.5))  # 随机间隔，别太规律
                x["detail_checked"] = True  # 抓过盖章（没描述也盖），不重复打平台
                if d.get("http404"):
                    x["status_label"] = "已关闭"
                    x["dead404"] = True
                    x["closed_suspect"] = True
                    print(f"[auto-detail] 死单标死: {x['title'][:16]}")
                    continue
                if d and d.get("desc") and len(d["desc"]) > len(x.get("desc") or ""):
                    x["desc"] = d["desc"]
                    lv, rs = scam_scan(x["title"], x["desc"])
                    x["risk_level"], x["risk_reasons"] = lv, rs
                    if d.get("deadline") and not x.get("deadline"):
                        x["deadline"] = d["deadline"]
                        x["expired"] = x["deadline"] < datetime.now().strftime("%Y-%m-%d")
            with _lock:
                save_tasks(merged)
            print(f"[auto-detail] 本轮补详情 {len(todo)} 条")
        now_s = datetime.now().strftime("%Y-%m-%d %H:%M")
        moved = 0
        with _lock:
            for x in merged:
                if not x.get("archived") and _is_dead_verdict(x):
                    x["archived"] = True
                    x["archive_reason"] = "meixi"
                    x["archived_at"] = now_s
                    moved += 1
            save_tasks(merged)
        msg += f"，没戏归档 {moved} 条"
        return {"ok": True, "msg": msg, "added": added, "dup": dup, "total": len(merged)}
    except FetchError as e:
        return {"ok": False, "msg": f"抓取失败：{e}"}
    except Exception as e:
        return {"ok": False, "msg": f"抓取异常：{e}"}
    finally:
        _fetch_state["running"] = False
        _fetch_state["message"] = ""


def do_fetch_details():
    """一键补全所有未盖章的一品威客详情（没描述也盖章 detail_checked）"""
    import time as _t
    import random as _r
    from adapters.epwk import fetch_detail
    from core import scam_scan
    _detail_state["running"] = True
    try:
        with _lock:
            tasks = load_tasks()
        todo = [t for t in tasks
                if t.get("source") == "一品威客" and t.get("platform_id")
                and not t.get("detail_checked")]
        ok = empty = dead = 0
        _detail_state["total"] = len(todo)
        _detail_state["done"] = 0
        for i, t in enumerate(todo, 1):
            d = fetch_detail(t["platform_id"])
            _t.sleep(_r.uniform(0.2, 1.5))
            t["detail_checked"] = True
            _detail_state["done"] = i
            if i % 10 == 0:  # 增量落盘：界面计数实时动，别等全完才写
                with _lock:
                    save_tasks(tasks)
            if d.get("http404"):
                t["status_label"] = "已关闭"
                t["dead404"] = True
                t["closed_suspect"] = True
                dead += 1
            else:
                if d and d.get("desc"):
                    t["desc"] = d["desc"]
                    ok += 1
                    lv, rs = scam_scan(t["title"], t["desc"])
                    t["risk_level"], t["risk_reasons"] = lv, rs
                    if d.get("deadline") and not t.get("deadline"):
                        t["deadline"] = d["deadline"]
                        t["expired"] = t["deadline"] < datetime.now().strftime("%Y-%m-%d")
                else:
                    empty += 1
        with _lock:
            save_tasks(tasks)
        print(f"[detail-all] 完成：有描述 {ok}，无描述 {empty}，死单 {dead}，共处理 {len(todo)}")
    except Exception as e:
        print(f"[detail-all] 异常: {e}")
    finally:
        _detail_state["running"] = False


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass  # 静默访问日志

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            with open(os.path.join(STATIC_DIR, "index.html"), "rb") as f:
                self._send(200, f.read(), "text/html; charset=utf-8")
        elif parsed.path == "/api/tasks":
            with _lock:
                tasks = load_tasks()
                counts = {}
                dstats = {"checked": 0, "unchecked": 0}
                for t in tasks:
                    counts[t.get("source", "?")] = counts.get(t.get("source", "?"), 0) + 1
                    if t.get("source") == "一品威客" and t.get("platform_id"):
                        if t.get("detail_checked"):
                            dstats["checked"] += 1
                        else:
                            dstats["unchecked"] += 1
                self._json({"tasks": tasks, "fetching": _fetch_state["running"],
                            "platform_counts": counts, "detail_stats": dstats})
        elif parsed.path == "/api/state":
            self._json({"fetching": _fetch_state["running"], "message": _fetch_state["message"],
                        "detail_running": _detail_state["running"],
                        "detail_done": _detail_state["done"], "detail_total": _detail_state["total"]})
        elif parsed.path == "/api/schedule":
            import time as _t
            nxt = _sched.get("next_ts", 0)
            self._json({"minutes": _sched.get("minutes", 0),
                        "platform": _sched.get("platform"),
                        "pages": _sched.get("pages"),
                        "sort": _sched.get("sort"),
                        "category": _sched.get("category"),
                        "next_at": _t.strftime("%H:%M:%S", _t.localtime(nxt)) if nxt else ""})
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length", 0))
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        except Exception:
            body = {}

        if parsed.path == "/api/detail":
            tid = body.get("id")
            tasks = load_tasks()
            t = next((x for x in tasks if x["id"] == tid), None)
            if not t:
                self._json({"ok": False, "msg": "库里没有这条任务"})
                return
            if t.get("source") == "一品威客" and t.get("platform_id"):
                from adapters.epwk import fetch_detail
                d = fetch_detail(t["platform_id"])
            elif t.get("url"):
                from fetcher import fetch_detail_zbj
                d = fetch_detail_zbj(t["url"])
            else:
                if t.get("source") == "八戒兼职微任务":
                    self._json({"ok": False, "msg": "八戒兼职微任务没有独立详情页：描述以列表接口返回为准（平台侧可能截断），无链接可拉"})
                else:
                    self._json({"ok": False, "msg": "这条任务没有可拉取的详情链接"})
                return
            if d.get("http404"):
                t["status_label"] = "已关闭"
                t["dead404"] = True
                t["closed_suspect"] = True
                save_tasks(tasks)
                self._json({"ok": True, "msg": "详情页 404：任务已被平台删除或关闭，已标死"})
                return
            if not d or not d.get("desc"):
                self._json({"ok": False, "msg": "详情页没拉到描述（可能被登录墙挡或页面改版）"})
                return
            if len(d["desc"]) > len(t.get("desc") or ""):
                t["desc"] = d["desc"]
                # 描述变了要重跑风控/模糊/截止日判定
                from core import scam_scan, parse_deadline
                lv, rs = scam_scan(t["title"], t["desc"])
                t["risk_level"], t["risk_reasons"] = lv, rs
                t["vague"] = bool(t["desc"]) and len(t["desc"]) < 15 and not re.search(r"\d", t["desc"])
                if d.get("deadline") and not t.get("deadline"):
                    t["deadline"] = d["deadline"]
                    t["expired"] = t["deadline"] < datetime.now().strftime("%Y-%m-%d")
                if d.get("bid_count") is not None:
                    t["prev_bid_count"] = t.get("bid_count")
                    t["bid_count"] = d["bid_count"]
                save_tasks(tasks)
                self._json({"ok": True, "msg": f"详情已拉取（{len(d['desc'])} 字），风控已重扫"})
            else:
                self._json({"ok": True, "msg": "详情无更新（库里描述已够长）"})
            return
        if parsed.path == "/api/fetch-details":
            if _detail_state["running"]:
                self._json({"ok": False, "msg": "补详情已在跑，等它结束"})
                return
            threading.Thread(target=do_fetch_details, daemon=True).start()
            self._json({"ok": True, "msg": "全量补详情已开始，按钮旁看进度"})
            return
        if parsed.path == "/api/schedule":
            import time as _t
            m = max(0, min(1440, int(body.get("minutes", 0))))
            _sched["minutes"] = m
            for k in ("platform", "pages", "sort", "category"):
                if k in body:
                    _sched[k] = body[k]
            _sched["next_ts"] = _t.time() + m * 60 if m > 0 else 0.0
            _save_sched()
            self._json({"ok": True,
                        "msg": f"定时抓取已开：每 {m} 分钟一轮" if m > 0 else "定时抓取已关闭"})
            return
        if parsed.path == "/api/fetch":
            pages = max(1, min(20, int(body.get("pages", 3))))
            sort = body.get("sort", "推荐")
            category = body.get("category")
            platform = body.get("platform", "zbj")
            # 抓取耗时，放线程里跑，接口立刻返回"已开始"
            if _fetch_state["running"]:
                self._json({"ok": False, "msg": "已有抓取在跑"})
                return
            t = threading.Thread(target=do_fetch, args=(pages, sort, category, platform), daemon=True)
            t.start()
            self._json({"ok": True, "msg": "抓取已开始，页面会自动刷新出结果"})

        elif parsed.path == "/api/update":
            tid = body.get("id")
            with _lock:
                tasks = load_tasks()
                found = False
                for t in tasks:
                    if t["id"] == tid:
                        found = True
                        if "status" in body:
                            t["status"] = body["status"]
                        if "note" in body:
                            t["note"] = body["note"][:300]
                if found:
                    save_tasks(tasks)
            self._json({"ok": found} if found else {"ok": False, "msg": "任务不存在"})

        elif parsed.path == "/api/delete":
            ids = body.get("ids") or [body.get("id")]
            ids = [i for i in ids if i]
            now_s = datetime.now().strftime("%Y-%m-%d %H:%M")
            with _lock:
                tasks = load_tasks()
                n = 0
                for t in tasks:
                    if t["id"] in ids and not t.get("archived"):
                        t["archived"] = True
                        t["archive_reason"] = "deleted"
                        t["archived_at"] = now_s
                        n += 1
                save_tasks(tasks)
            self._json({"ok": n > 0, "removed": n,
                        "msg": f"已移入回收站 {n} 条" if n else "任务不存在"})
        elif parsed.path == "/api/restore":
            tid = body.get("id")
            with _lock:
                tasks = load_tasks()
                n = 0
                for t in tasks:
                    if t["id"] == tid and t.get("archived"):
                        t["archived"] = False
                        t["archive_reason"] = ""
                        t["archived_at"] = ""
                        n += 1
                if n:
                    save_tasks(tasks)
            self._json({"ok": n > 0, "msg": "已捞回任务列表" if n else "任务不在回收站"})
        else:
            self._json({"error": "not found"}, 404)


def pick_port(start=PORT_DEFAULT):
    import socket
    for port in range(start, start + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    return start


def main():
    port = pick_port()
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    _load_sched()
    if _sched.get("minutes", 0) > 0:
        import time as _t
        _sched["next_ts"] = _t.time() + _sched["minutes"] * 60  # 重启后重排下一轮
    threading.Thread(target=sched_loop, daemon=True).start()
    url = f"http://127.0.0.1:{port}"
    print("=" * 50)
    print("  任务雷达已启动")
    print(f"  地址: {url}")
    print("  关闭: 直接关掉本窗口，或按 Ctrl+C")
    print("=" * 50)
    threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已关闭")


if __name__ == "__main__":
    main()