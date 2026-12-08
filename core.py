# -*- coding: utf-8 -*-
"""任务雷达 - 核心模块：数据模型、去重、防钓鱼评分、技能匹配、存储"""
import json, os, re, hashlib, difflib
from datetime import datetime, date, timedelta

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
TASKS_FILE = os.path.join(DATA_DIR, "tasks.json")

# ---------- 防钓鱼词库 ----------
# 红：高度疑似诈骗（命中即红标）
RED_WORDS = [
    "押金", "培训费", "交钱", "缴费", "会费", "入会费", "保证金", "诚意金",
    "垫付", "垫资", "刷单", "传销", "拉人头", "发展下线",
    "加QQ", "加qq", "加Q", "加微信", "扫码", "扫码领", "二维码领",
    "先交", "预付", "定金后返",
]
# 黄：需要警惕的话术（命中打黄标）
YELLOW_WORDS = [
    "日结", "高薪", "轻松月入", "轻松赚", "零基础", "无门槛", "手机可做",
    "手机操作", "在家做", "点点手机", "点赞", "评论员", "打字员", "手工活",
    "串珠", "带徒弟", "免费带", "免费教", "试稿", "免费做", "先试做",
    "私信", "红包", "一单一结", "动动手指",
    # 2026-12-07 扩充：收费型/分销型/画饼型话术（正经外包单的坑往往长这样）
    "押金", "培训费", "入会费", "加盟费", "岗前收费", "免费培训",
    "代理招募", "拉分销", "拉人头返", "代运营", "点击赚", "挂机",
    "躺赚", "日入", "月入过万", "分成模式", "先盈利后分配",
]
# ---------- 合规黑词库（灰黑产/违法单，命中即红标）----------
ILLEGAL_WORDS = [
    "代刷", "刷量", "刷单", "养号", "群控", "接码", "代收验证", "短信验证代",
    "代实名", "出租账号", "出租微信", "出租QQ", "账号出租", "四件套",
    "跑分", "洗钱", "收款码出租", "对公账户出租",
    "博彩", "赌博", "六合彩", "私服", "外挂", "破解版",
    "色情", "擦边", "代聊", "荐股", "带单操盘",
    "收集个人信息", "身份证照片", "户籍信息", "学生信息", "家长信息", "通讯录资源",
    # 隐蔽监控类（2026-12-07 因鸿蒙"同屏软件"伪装单补：远程录别人手机属灰黑产边缘）
    "远程录音", "远程录制", "被控端",
]
# ---------- 疑似已关闭词（招到人没撤单）----------
CLOSED_WORDS = ["已找到", "已招到", "已选定", "停止招募", "不再接收", "已中标", "招募结束"]
# ---------- 截止日上下文词 ----------
DEADLINE_CTX = r"截止|截至|为止|之前|前|以内"


def parse_deadline(text):
    """从标题/描述解析截止日，返回 date 或 None"""
    if not text:
        return None
    today = date.today()
    # 带年份的日期 + 上下文词
    for m in re.finditer(r"(\d{4})年\s*(\d{1,2})月\s*(\d{1,2})日?", text):
        y, mo, d = map(int, m.groups())
        try:
            dt = date(y, mo, d)
        except ValueError:
            continue
        ctx = text[max(0, m.start() - 10):m.end() + 10]
        if re.search(DEADLINE_CTX, ctx) or re.search(r"截止|截至", text):
            return dt
    # 不带年份的日期 + 上下文词
    for m in re.finditer(r"(?<!\d)(\d{1,2})月\s*(\d{1,2})日?", text):
        mo, d = map(int, m.groups())
        ctx = text[max(0, m.start() - 12):m.end() + 12]
        if not re.search(DEADLINE_CTX, ctx):
            continue
        try:
            dt = date(today.year, mo, d)
        except ValueError:
            continue
        # 跨年兜底：仅当今年日期已过去60天以上才跳明年（微任务截止期很少超过2个月）
        if dt < today - timedelta(days=60):
            try:
                dt2 = date(today.year + 1, mo, d)
            except ValueError:
                dt2 = None
            if dt2 and dt2 >= today:
                dt = dt2
        return dt
    return None
# ---------- 技能匹配词（爸爸的技术栈）----------
SKILL_WORDS = [
    "python", "爬虫", "自动化", "脚本", "数据分析", "excel", "办公",
    "网站", "小程序", "app开发", "软件开发", "系统开发", "前端", "后端",
    "AI", "人工智能", "大模型", "智能体", "agent", "chatgpt", "gpt",
    "数据库", "爬虫", "抓取", "插件", "工具开发", "程序",
]

BUDGET_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[-~至]\s*(\d+(?:\.\d+)?)\s*元?|(\d+(?:\.\d+)?)\s*元?\s*以下|(\d+(?:\.\d+)?)\s*元?\s*以上|(\d+(?:\.\d+)?)\s*元")


def parse_budget(text):
    """从预算文本提取 (min, max)，提取不到返回 (None, None)
    支持：区间/以下/以上/裸金额/「万」单位/￥前缀（一品威客格式）"""
    if not text:
        return (None, None)
    t = text.replace("￥", "").replace("¥", "")
    t = re.sub(r"(\d+(?:\.\d+)?)\s*万", lambda m: str(int(float(m.group(1)) * 10000)), t)
    if re.search(r"\d", t) and not re.search(r"元", t):
        t += "元"
    m = BUDGET_RE.search(t)
    if not m:
        return (None, None)
    if m.group(1):
        return (float(m.group(1)), float(m.group(2)))
    if m.group(3):
        return (0.0, float(m.group(3)))
    if m.group(4):
        return (float(m.group(4)), None)  # 「以上」= 无上限，用 None（Infinity 不是合法 JSON）
    if m.group(5):
        v = float(m.group(5))
        return (v, v)
    return (None, None)


def normalize_title(title):
    """标题归一化：去空白、标点、常见前缀"""
    t = re.sub(r"[\s\u3000]+", "", title or "")
    t = re.sub(r'[\s\u3000，。！？、：；\u201c\u201d\u2018\u2019"\'（）()\[\]【】<>《》\-~—_·.]+', "", t)
    return t.lower()


def make_key(title, budget_text, platform_id=None):
    """去重主键：有平台真ID用真ID，否则归一化标题+预算"""
    if platform_id:
        return "pid:" + platform_id
    raw = normalize_title(title) + "|" + (budget_text or "")
    return hashlib.md5(raw.encode("utf-8")).hexdigest()[:16]


def scam_scan(title, desc):
    """防钓鱼+合规扫描：返回 (level, reasons)  level: 0正常 1警惕 2高危"""
    text = (title or "") + " " + (desc or "")
    illegal_hits = [w for w in ILLEGAL_WORDS if w.lower() in text.lower()]
    red_hits = [w for w in RED_WORDS if w.lower() in text.lower()]
    yellow_hits = [w for w in YELLOW_WORDS if w in text]
    if illegal_hits:
        return 2, ["合规黑词：" + "、".join(illegal_hits)]
    if red_hits:
        return 2, ["高危词：" + "、".join(red_hits)]
    if yellow_hits:
        return 1, ["警惕词：" + "、".join(yellow_hits)]
    return 0, []


def skill_match(title, desc, tags):
    """技能匹配：返回命中的技能词列表"""
    text = ((title or "") + " " + (desc or "") + " " + " ".join(tags or "")).lower()
    hits = []
    for w in SKILL_WORDS:
        wl = w.lower()
        # AI 这类短词用词边界，避免误命中
        if wl in ("ai", "gpt", "app", "excel"):
            if re.search(r"(?<![a-z])" + re.escape(wl) + r"(?![a-z])", text):
                hits.append(w)
        elif wl in text:
            hits.append(w)
    return hits


def new_task(raw, source="八戒兼职微任务"):
    """把抓取/导入的原始 dict 转成标准任务记录"""
    title = (raw.get("title") or "").strip()
    desc = (raw.get("desc") or "").strip()
    budget_text = (raw.get("budget") or "").strip()
    bmin, bmax = parse_budget(budget_text)
    level, reasons = scam_scan(title, desc)
    tags = raw.get("tags") or []
    # 截止日 / 疑似已关闭 / 需求过简
    deadline = parse_deadline((title or "") + " " + (desc or ""))
    expired = bool(deadline and deadline < date.today())
    closed_suspect = any(w in (title + desc) for w in CLOSED_WORDS)
    vague = bool(desc) and len(desc) < 15 and not re.search(r"\d", desc)
    return {
        "id": hashlib.md5((title + desc + datetime.now().isoformat()).encode()).hexdigest()[:12],
        "key": make_key(title, budget_text, raw.get("platform_id")),
        "platform_id": raw.get("platform_id") or "",
        "task_status": raw.get("task_status"),
        "title": title,
        "desc": desc[:500],
        "category": raw.get("category") or raw.get("type") or "",
        "tags": tags,
        "budget_text": budget_text,
        "budget_min": bmin,
        "budget_max": bmax,
        "source": source,
        "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "status": "new",       # new / interested / applied / ignored
        "note": "",
        "risk_level": level,
        "risk_reasons": reasons,
        "skill_match": skill_match(title, desc, tags),
        "deadline": deadline.isoformat() if deadline else "",
        "expired": expired,
        "closed_suspect": closed_suspect,
        "vague": vague,
        "bid_count": raw.get("bid_count"),
        "prev_bid_count": None,
        "view_count": raw.get("view_count"),
        "status_label": raw.get("status_label") or "",
        "remain_text": raw.get("remain_text") or "",
        "url": raw.get("url") or "",
    }


# ---------- 存储 ----------
def load_tasks():
    if not os.path.exists(TASKS_FILE):
        return []
    try:
        with open(TASKS_FILE, "r", encoding="utf-8") as f:
            tasks = json.load(f)
    except Exception:
        return []
    # 消毒非法浮点：老数据可能混进 Infinity/NaN，浏览器端严格 JSON 解析会直接炸
    for t in tasks:
        for k in ("budget_min", "budget_max"):
            v = t.get(k)
            if isinstance(v, float) and not (v == v and abs(v) != float("inf")):
                t[k] = None
    return tasks


def save_tasks(tasks):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = TASKS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(tasks, f, ensure_ascii=False, indent=1)
    os.replace(tmp, TASKS_FILE)


def merge_tasks(existing, new_list):
    """去重合并：完全同键 or 标题相似度>=0.92 视为重复
    返回 (合并后列表, 新增数, 重复数)"""
    result = list(existing)
    added, dup = 0, 0
    norm_cache = [(normalize_title(t["title"]), t) for t in result]
    for nt in new_list:
        nkey = nt["key"]
        ntitle = normalize_title(nt["title"])
        hit = None
        for t in result:
            if t["key"] == nkey:
                hit = t
                break
        if hit is None and ntitle:
            # 模糊匹配（只和近期任务比，控制开销）
            for norm_t, t in norm_cache[-300:]:
                if norm_t and ntitle and difflib.SequenceMatcher(None, norm_t, ntitle).ratio() >= 0.92:
                    hit = t
                    break
        if hit:
            dup += 1
            # 保留最新抓取时间，预算等字段刷新
            hit["fetched_at"] = nt["fetched_at"]
            hit["budget_text"] = hit["budget_text"] or nt["budget_text"]
            # 投标人数/状态刷新：变了就把旧值存进 prev 供界面显示增量
            if nt.get("bid_count") is not None and nt["bid_count"] != hit.get("bid_count"):
                hit["prev_bid_count"] = hit.get("bid_count")
                hit["bid_count"] = nt["bid_count"]
            if nt.get("status_label"):
                hit["status_label"] = nt["status_label"]
            if nt.get("remain_text"):
                hit["remain_text"] = nt["remain_text"]
            if nt.get("url") and not hit.get("url"):
                hit["url"] = nt["url"]
        else:
            result.append(nt)
            added += 1
    return result, added, dup