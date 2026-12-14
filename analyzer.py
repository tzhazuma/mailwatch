# -*- coding: utf-8 -*-
"""邮件解析与分类：解码标题/正文、关键词分类、截止日期抽取、优先级打分。"""
import re
import datetime
from email.header import decode_header
from email.utils import parseaddr, parsedate_to_datetime

# 每个类别：weight 权重；subject 标题关键词（可含英文，按词边界匹配）；
# body 正文强短语（只在正文出现的弱词不算，避免"感谢你报名"这类误报）
RULES = [
    {
        "name": "报名", "weight": 3,
        "subject": ["报名", "招新", "招募", "预约", "申请", "登记", "填报", "选拔", "面试",
                    "申报", "抢课", "选课", "补选", "退课", "征集", "志愿者",
                    "sign up", "sign-up", "signup", "registration", "register", "rsvp",
                    "apply now", "application deadline"],
        "body": ["报名通道", "报名链接", "报名方式", "报名入口", "报名表", "报名问卷",
                 "报名截止", "开始报名", "开放报名", "欢迎报名", "点击报名", "扫码报名",
                 "报名地址", "报名网址", "报名须知", "名额有限", "名额有限，先到先得",
                 "招新", "招募", "预约通道", "预约方式", "申请通道", "申报通道",
                 "请于.*前报名", "填写报名"],
    },
    {
        "name": "截止", "weight": 3,
        "subject": ["截止", "最后一天", "最后期限", "额满", "即将关闭", "截至",
                    "deadline", "due by", "closes on", "last day"],
        "body": ["截止日期", "截止时间", "报名截止", "提交截止", "前提交", "前完成",
                 "前务必", "之前提交", "之前完成", "不晚于", "最晚于", "逾期不再",
                 "逾期将不", "额满为止", "先到先得", "名额有限"],
    },
    {
        "name": "学业", "weight": 2,
        "subject": ["考试", "作业", "成绩", "论文", "答辩", "实验", "课程", "选课", "退课",
                    "quiz", "exam", "assignment", "gradescope", "project"],
        "body": ["提交作业", "作业提交", "考试安排", "成绩公布", "补考", "重修"],
    },
    {
        "name": "验证码", "weight": 2,
        "subject": ["验证码", "安全码", "动态口令", "verification code", "登录确认"],
        "body": ["您的验证码", "验证码为", "一次性验证码"],
    },
    {
        "name": "讲座活动", "weight": 1,
        "subject": ["讲座", "宣讲", "报告", "论坛", "沙龙", "分享会", "活动", "赛事",
                    "比赛", "竞赛", "培训", "工作坊", "预告", "会议",
                    "workshop", "colloquium", "seminar", "lecture", "talk"],
        "body": [],
    },
    {
        "name": "行政", "weight": 1,
        "subject": ["通知", "公示", "补助", "奖学金", "缴费", "住宿", "校园", "安排",
                    "提醒", "公告", "停开", "暂停开放"],
        "body": [],
    },
]

NOISE = ["退订", "unsubscribe", "广告", "推广", "发票", "账单", "营销"]

DATE_PATTERNS = [
    re.compile(r"(20\d{2})\s*[-/年.]\s*(\d{1,2})\s*[-/月.]\s*(\d{1,2})\s*日?"),
    re.compile(r"(\d{1,2})\s*月\s*(\d{1,2})\s*日"),
    re.compile(r"(\d{1,2})\s*[/-]\s*(\d{1,2})(?!\s*[:：]\d)"),
]
DEADLINE_HINT = re.compile(r"截止|截至|之前|以前|前提交|前完成|前报名|前务必|deadline|due|ddl|最晚|不晚于|逾期")
TIME_PATTERN = re.compile(r"(\d{1,2})\s*[:：点]\s*(\d{1,2})?")
CONFIDENCE_WINDOW = 45  # 日期与提示词的最大字符距离


def decode_header_str(value):
    if not value:
        return ""
    out = []
    for part, enc in decode_header(value):
        if isinstance(part, bytes):
            for c in (enc or "utf-8", "utf-8", "gb18030", "latin-1"):
                try:
                    out.append(part.decode(c))
                    break
                except (LookupError, UnicodeDecodeError):
                    continue
            else:
                out.append(part.decode("utf-8", "ignore"))
        else:
            out.append(part)
    return "".join(out).replace("\r", "").replace("\n", " ").strip()


def strip_html(html):
    html = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
    # 保留 a 标签的 href，否则报名链接会在去标签时丢失
    html = re.sub(r"""(?is)<a\b[^>]*?href\s*=\s*["']([^"']+)["'][^>]*>""", r" \1 ", html)
    html = re.sub(r"(?s)<[^>]+>", " ", html)
    html = (html.replace("&nbsp;", " ").replace("&amp;", "&")
                .replace("&lt;", "<").replace("&gt;", ">"))
    return re.sub(r"[ \t\u3000]+", " ", html)


URL_PATTERN = re.compile(r"https?://[^\s<>\"'）)】\]】，。、；：！？\u4e00-\u9fff]+")
LINK_HINT = re.compile(r"报名|问卷|表单|登记|预约|通道|入口|链接|apply|register|form|signup|sign-up")


def extract_links(text, limit=2):
    """挑出最可能是报名入口的链接：附近有'报名/问卷/表单'等词的优先，其次取短的。"""
    seen = set()
    scored = []
    for m in URL_PATTERN.finditer(text):
        url = m.group(0).rstrip(".,;:!?'\"")
        if url in seen or len(url) > 160:
            continue
        seen.add(url)
        ctx = text[max(0, m.start() - 80):m.start()]
        score = 0 if LINK_HINT.search(ctx) else 1
        scored.append((score, len(url), url))
    scored.sort()
    return [url for _, _, url in scored[:limit]]


def extract_text(msg, limit=8000):
    """返回 (纯文本正文, 是否含附件)。"""
    texts = []
    has_attachment = False
    parts = msg.walk() if msg.is_multipart() else [msg]
    for part in parts:
        disp = str(part.get("Content-Disposition") or "")
        ctype = part.get_content_type()
        if part.get_filename() or "attachment" in disp.lower():
            has_attachment = True
            continue
        if ctype not in ("text/plain", "text/html"):
            continue
        try:
            payload = part.get_payload(decode=True) or b""
        except Exception:
            continue
        charset = part.get_content_charset() or "utf-8"
        body = None
        for c in (charset, "utf-8", "gb18030", "latin-1"):
            try:
                body = payload.decode(c)
                break
            except (LookupError, UnicodeDecodeError):
                continue
        if body is None:
            body = payload.decode("utf-8", "ignore")
        if ctype == "text/html":
            body = strip_html(body)
        texts.append(body)
    text = "\n".join(texts)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:limit], has_attachment


def _hit(keyword, text):
    """中文用子串匹配；英文按词边界匹配，避免 'application' 命中普通句子。"""
    if keyword.isascii():
        return re.search(r"\b" + re.escape(keyword) + r"\b", text, re.I) is not None
    return keyword in text


def extract_deadline(text, now=None):
    """抽取最可能的截止时间。返回 (datetime, 是否可信)。

    可信 = 日期附近 CONFIDENCE_WINDOW 字符内出现"截止/之前/逾期"等提示词。
    """
    now = now or datetime.datetime.now()
    hints = [m.start() for m in DEADLINE_HINT.finditer(text)]
    best = None
    for pat in DATE_PATTERNS:
        for m in pat.finditer(text):
            groups = m.groups()
            try:
                if len(groups) == 3:
                    y, mo, d = int(groups[0]), int(groups[1]), int(groups[2])
                else:
                    y, mo, d = now.year, int(groups[0]), int(groups[1])
                if not (1 <= mo <= 12 and 1 <= d <= 31):
                    continue
                cand = datetime.datetime(y, mo, d)
            except ValueError:
                continue
            days = (cand.date() - now.date()).days
            if len(groups) == 2 and days < 0:
                cand = cand.replace(year=now.year + 1)
                days = (cand.date() - now.date()).days
            if days < -1 or days > 120:
                continue
            dist = min((abs(m.start() - h) for h in hints), default=999)
            tm = TIME_PATTERN.search(text, m.end(), m.end() + 12)
            if tm:
                hh, mm = int(tm.group(1)), int(tm.group(2) or 0)
                if 0 <= hh <= 23 and 0 <= mm <= 59:
                    cand = cand.replace(hour=hh, minute=mm)
            confident = dist <= CONFIDENCE_WINDOW
            score = (0 if confident else 1000) + dist
            if best is None or score < best[0]:
                best = (score, cand, confident)
    if not best:
        return None, False
    return best[1], best[2]


def analyze(msg, now=None):
    now = now or datetime.datetime.now()
    subject = decode_header_str(msg.get("Subject"))
    sender_raw = decode_header_str(msg.get("From"))
    sender_name, sender_addr = parseaddr(sender_raw)
    try:
        dt = parsedate_to_datetime(msg.get("Date"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone(datetime.timedelta(hours=8)))
        dt = dt.astimezone(datetime.timezone(datetime.timedelta(hours=8)))
    except Exception:
        dt = now
    body, has_attachment = extract_text(msg)
    subj_l, body_l = subject.lower(), body.lower()

    categories, hits, weight = [], [], 0
    for rule in RULES:
        s_hits = [k for k in rule["subject"] if _hit(k, subj_l)]
        b_hits = [k for k in rule["body"] if _hit(k, body_l)]
        if s_hits or b_hits:
            categories.append(rule["name"])
            hits.extend(s_hits + b_hits)
            weight = max(weight, rule["weight"])

    if any(n in subj_l or n in body_l for n in NOISE):
        weight = max(0, weight - 1)

    deadline, confident = extract_deadline(body or subject, now)
    days_left = (deadline.date() - now.date()).days if deadline else None

    action = bool({"报名", "截止"} & set(categories))
    if weight >= 3:
        urgent = False
        if days_left is not None:
            if "报名" in categories and days_left <= 2:
                urgent = True
            elif "截止" in categories and confident and days_left <= 3:
                urgent = True
        level = "紧急" if urgent else "重要"
    elif weight == 2:
        level = "重要"
    elif weight == 1:
        level = "普通"
    else:
        level = "忽略"

    snippet = re.sub(r"\s+", " ", body)[:160]
    unique = []
    for k in sorted(set(hits), key=len, reverse=True):
        if not any(k in kept for kept in unique):
            unique.append(k)
    return {
        "subject": subject,
        "sender_name": sender_name,
        "sender_addr": sender_addr,
        "date": dt,
        "body": body,
        "snippet": snippet,
        "has_attachment": has_attachment,
        "categories": categories,
        "keywords": unique[:8],
        "weight": weight,
        "level": level,
        "deadline": deadline,
        "deadline_confident": confident,
        "days_left": days_left,
        "links": extract_links(body),
    }


def format_alert(info):
    tag = {"紧急": "🚨", "重要": "📌", "普通": "📨", "忽略": "·"}[info["level"]]
    cats = " / ".join(info["categories"]) or "未分类"
    lines = [
        f"{tag}【{info['level']}｜{cats}】{info['subject']}",
        f"发件人：{info['sender_name'] or info['sender_addr']} <{info['sender_addr']}>",
        f"时间：{info['date']:%Y-%m-%d %H:%M}",
    ]
    if info["deadline"]:
        left = info["days_left"]
        when = "今天" if left == 0 else (f"剩 {left} 天" if left > 0 else "已过期")
        label = "截止" if info["deadline_confident"] else "文中日期（疑似截止）"
        lines.append(f"{label}：{info['deadline']:%Y-%m-%d %H:%M}（{when}）")
    if info["keywords"]:
        lines.append("命中：" + "、".join(info["keywords"]))
    for url in info.get("links") or []:
        lines.append(f"链接：{url}")
    if info["snippet"]:
        lines.append("摘要：" + info["snippet"])
    return "\n".join(lines)
