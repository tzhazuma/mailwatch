# -*- coding: utf-8 -*-
"""上科大邮箱监控：轮询 IMAP -> 分析 -> 对报名/截止类邮件实时推送微信/QQ。

用法：
  python mailwatch.py --once            # 检查一次新邮件
  python mailwatch.py --bootstrap 7     # 回溯最近 7 天，输出分析结果（不推送）
  python mailwatch.py --selftest        # 向所有已启用通道发测试消息
  python mailwatch.py --chat "问题"      # 用 AI 就最近邮件提问（本地，不推送）
  python mailwatch.py                   # 常驻轮询（默认 60 秒）
"""
import argparse
import email
import imaplib
import json
import logging
import os
import re
import sys
import threading
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

import analyzer  # noqa: E402
import notifiers  # noqa: E402

try:
    import ai as ai_mod
except Exception:  # noqa: BLE001
    ai_mod = None

CONFIG_PATH = BASE / "config.json"
STATE_PATH = BASE / "state.json"
LOG_PATH = BASE / "mailwatch.log"

log = logging.getLogger("mailwatch")


def setup_logging(verbose=False):
    handlers = [logging.FileHandler(LOG_PATH, encoding="utf-8")]
    if sys.stdout is not None:  # pythonw 下没有 stdout
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=handlers,
    )


def load_config(path=CONFIG_PATH):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def load_state():
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except Exception:
            log.warning("state.json 损坏，重新初始化")
    return {"last_uid": 0, "uidvalidity": None, "notified": [], "recent": []}


def save_state(state):
    state["notified"] = state.get("notified", [])[-500:]
    state["recent"] = state.get("recent", [])[-60:]
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def connect(mail):
    host = mail.get("imap_host", "imap.shanghaitech.edu.cn")
    port = int(mail.get("imap_port", 993))
    log.info("连接 %s:%s", host, port)
    m = imaplib.IMAP4_SSL(host, port, timeout=30)
    m.login(mail["address"], mail["password"])
    m.select(mail.get("mailbox", "INBOX"))
    return m


def parse_fetch(data):
    for part in data:
        if isinstance(part, tuple) and isinstance(part[1], (bytes, bytearray)):
            return email.message_from_bytes(part[1])
    return None


def fetch_new(m, last_uid, limit=50):
    """返回 [(uid, message)]，按 UID 升序。"""
    typ, data = m.uid("SEARCH", None, f"UID {last_uid + 1}:*")
    if typ != "OK":
        return []
    uids = [int(x) for x in (data[0] or b"").split()]
    uids = [u for u in uids if u > last_uid][:limit]
    out = []
    for uid in uids:
        typ, data = m.uid("FETCH", str(uid), "(BODY.PEEK[])")
        if typ != "OK":
            continue
        msg = parse_fetch(data)
        if msg is not None:
            out.append((uid, msg))
    return out


def fetch_recent(m, days=7, limit=200):
    import datetime
    since = (datetime.date.today() - datetime.timedelta(days=days)).strftime("%d-%b-%Y")
    typ, data = m.uid("SEARCH", None, f"SINCE {since}")
    if typ != "OK":
        return []
    uids = [int(x) for x in (data[0] or b"").split()][-limit:]
    out = []
    for uid in uids:
        typ, data = m.uid("FETCH", str(uid), "(BODY.PEEK[])")
        if typ != "OK":
            continue
        msg = parse_fetch(data)
        if msg is not None:
            out.append((uid, msg))
    return out


SELF_ALERT = re.compile(r"^\[(紧急|重要|普通|测试)\]")


def should_notify(info, cfg):
    watch = cfg.get("watch", {})
    # 防止自己发出的提醒邮件又被当成新邮件再次提醒
    if SELF_ALERT.match(info["subject"]):
        return False
    min_weight = int(watch.get("min_level", 2))
    if info["weight"] < min_weight:
        return False
    cats = watch.get("categories") or []
    if cats and not set(cats) & set(info["categories"]):
        return False
    if watch.get("ignore_senders"):
        if any(s.lower() in info["sender_addr"].lower() for s in watch["ignore_senders"]):
            return False
    return True


def build_ai(cfg):
    a = cfg.get("ai") or {}
    if not a.get("enabled") or ai_mod is None:
        return None
    if not a.get("api_key"):
        log.warning("ai.enabled 为 true 但未配置 api_key，AI 功能关闭")
        return None
    try:
        return ai_mod.AIClient(a)
    except Exception as e:  # noqa: BLE001
        log.warning("AI 客户端初始化失败：%s", e)
        return None


def record_recent(state, info, ai_summary=None):
    rec = {
        "date": info["date"].strftime("%Y-%m-%d %H:%M"),
        "subject": info["subject"][:80],
        "sender": info["sender_name"] or info["sender_addr"],
        "level": info["level"],
        "categories": info["categories"],
        "deadline": info["deadline"].strftime("%Y-%m-%d %H:%M") if info["deadline"] else None,
        "links": info.get("links") or [],
    }
    if ai_summary:
        rec["ai"] = ai_summary[:300]
    recent = state.setdefault("recent", [])
    if recent and recent[-1].get("subject") == rec["subject"] and recent[-1].get("date") == rec["date"]:
        return
    recent.append(rec)


def enrich_with_ai(info, cfg, client):
    """对需要提醒的邮件生成 AI 摘要，失败不影响推送。"""
    if client is None:
        return None
    levels = (cfg.get("ai") or {}).get("summary_levels") or ["紧急", "重要"]
    if info["level"] not in levels:
        return None
    try:
        summary = client.summarize_email(info)
        log.info("AI 摘要生成成功：%s", info["subject"][:30])
        return summary
    except Exception as e:  # noqa: BLE001
        log.warning("AI 摘要失败：%s", e)
        return None


def notify(info, cfg, pushers, dry_run=False):
    text = analyzer.format_alert(info)
    if info.get("ai_summary"):
        text += "\nAI：" + info["ai_summary"].replace("\n", " ")
    title = f"[{info['level']}] {info['subject'][:40]}"
    if dry_run:
        print(text)
        print("-" * 60)
        return True
    ok = False
    for p in pushers:
        levels = getattr(p, "levels", None)
        if levels and info["level"] not in levels:
            continue
        for attempt in range(3):
            try:
                p.send(title, text, info["level"])
                log.info("推送成功 via %s: %s", p.name, info["subject"][:40])
                ok = True
                break
            except Exception as e:
                log.warning("推送失败 via %s (第%d次): %s", p.name, attempt + 1, e)
                time.sleep(2 * (attempt + 1))
    return ok


def cmd_once(cfg, state, pushers, dry_run=False, client=None):
    m = connect(cfg["mail"])
    try:
        typ, data = m.status(cfg["mail"].get("mailbox", "INBOX"), "(UIDVALIDITY UIDNEXT)")
        raw = data[0].decode() if data and data[0] else ""
        mv = re.search(r"UIDVALIDITY (\d+)", raw)
        uidvalidity = mv.group(1) if mv else None
        if state.get("uidvalidity") and uidvalidity and state["uidvalidity"] != uidvalidity:
            log.warning("UIDVALIDITY 变化，重置 last_uid")
            state["last_uid"] = 0
        state["uidvalidity"] = uidvalidity

        if state["last_uid"] == 0:
            typ, data = m.uid("SEARCH", None, "ALL")
            uids = [int(x) for x in (data[0] or b"").split()]
            state["last_uid"] = max(uids) if uids else 0
            log.info("首次运行，记录基线 last_uid=%s（不推送历史邮件）", state["last_uid"])
            save_state(state)
            return 0

        batch = fetch_new(m, state["last_uid"])
        if not batch:
            log.info("无新邮件 (last_uid=%s)", state["last_uid"])
            return 0
        log.info("发现 %d 封新邮件", len(batch))
        count = 0
        for uid, msg in batch:
            info = analyzer.analyze(msg)
            log.info("UID %s | %s | %s | %s", uid, info["level"],
                     "/".join(info["categories"]) or "-", info["subject"][:50])
            summary = None
            if should_notify(info, cfg):
                summary = enrich_with_ai(info, cfg, client)
                if summary:
                    info["ai_summary"] = summary
                if notify(info, cfg, pushers, dry_run=dry_run):
                    count += 1
                    state.setdefault("notified", []).append(uid)
            record_recent(state, info, summary)
            state["last_uid"] = max(state["last_uid"], uid)
        save_state(state)
        return count
    finally:
        try:
            m.logout()
        except Exception:
            pass


def cmd_bootstrap(cfg, days, dry_run=True):
    m = connect(cfg["mail"])
    try:
        batch = fetch_recent(m, days=days)
        stats = {}
        for uid, msg in batch:
            info = analyzer.analyze(msg)
            stats[info["level"]] = stats.get(info["level"], 0) + 1
            if should_notify(info, cfg):
                notify(info, cfg, [], dry_run=True)
        log.info("共 %d 封，分布：%s", len(batch), stats)
        return len(batch)
    finally:
        try:
            m.logout()
        except Exception:
            pass


def seed_recent(cfg, state, days=7):
    """把最近几天的邮件记进 state.recent，供 AI 问答使用（不推送）。"""
    m = connect(cfg["mail"])
    try:
        for _, msg in fetch_recent(m, days=days):
            record_recent(state, analyzer.analyze(msg))
        save_state(state)
        log.info("已载入最近 %d 天共 %d 封邮件供 AI 问答", days, len(state.get("recent", [])))
    finally:
        try:
            m.logout()
        except Exception:
            pass


def cmd_chat(cfg, state, question, client):
    if client is None:
        log.error("AI 未启用或未配置 api_key，无法问答")
        return None
    if not state.get("recent"):
        seed_recent(cfg, state)
    context = ai_mod.build_context(state.get("recent", []))
    answer = client.answer(question, context)
    print(answer)
    return answer


def clawbot_chat_loop(cfg, state, client):
    """轮询用户在微信 ClawBot 里发来的消息，用 AI 回答后推回去。"""
    cc = cfg.get("clawbot_chat") or {}
    token = cc.get("token")
    secret = cc.get("secret_key")
    if not (token and secret):
        log.warning("clawbot_chat 已启用但缺少 token/secret_key，对话功能关闭")
        return
    interval = int(cc.get("poll_interval", 20))
    reply_name = cc.get("reply_channel", "pushplus_clawbot")
    pusher = next((p for p in notifiers.build_notifiers(cfg) if p.name == reply_name), None)
    if pusher is None:
        log.warning("找不到回复通道 %s，ClawBot 对话关闭", reply_name)
        return
    api = notifiers.PushPlusOpen(token, secret)
    seen = {}
    log.info("ClawBot 对话已启动，每 %d 秒读取一次消息", interval)
    while True:
        try:
            for text in api.clawbot_messages():
                key = text.strip()
                now = time.time()
                if not key or (key in seen and now - seen[key] < 600):
                    continue
                seen[key] = now
                seen = {k: v for k, v in seen.items() if now - v < 3600}
                log.info("收到 ClawBot 消息：%s", key[:50])
                context = ai_mod.build_context(state.get("recent", []))
                try:
                    answer = client.answer(key, context)
                except Exception as e:  # noqa: BLE001
                    answer = f"AI 暂时不可用：{e}"
                pusher.send("回复", answer, "重要")
                log.info("已回复 ClawBot")
        except Exception as e:  # noqa: BLE001
            log.warning("ClawBot 对话轮询出错：%s", e)
        time.sleep(interval)


def cmd_selftest(cfg, pushers):
    title = "[测试] 上科大邮箱监控"
    body = ("🚨【紧急｜报名 / 截止】这是一条测试消息\n"
            "发件人：mailwatch\n"
            "时间：%s\n"
            "截止：明天 12:00（剩 1 天）\n"
            "命中：报名、截止\n"
            "如果微信/QQ 收到本条，说明推送通道配置成功。"
            % time.strftime("%Y-%m-%d %H:%M"))
    results = {}
    for p in pushers:
        try:
            p.send(title, body, "紧急")
            results[p.name] = "OK"
        except Exception as e:
            results[p.name] = f"FAIL: {e}"
    log.info("自检结果：%s", results)
    return results


def acquire_lock():
    """单实例锁：避免计划任务和手动启动同时跑两份。"""
    try:
        import msvcrt
    except ImportError:
        return True
    f = open(BASE / "mailwatch.lock", "a+")
    f.seek(0)
    if not f.read(1):
        f.write("1")
        f.flush()
    f.seek(0)
    try:
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        f.close()
        return None
    return f


def main():
    ap = argparse.ArgumentParser(description="上科大邮箱监控 + 微信/QQ 提醒")
    ap.add_argument("--config", default=str(CONFIG_PATH))
    ap.add_argument("--once", action="store_true", help="只检查一次")
    ap.add_argument("--bootstrap", type=int, metavar="DAYS", help="回溯分析最近 N 天（不推送）")
    ap.add_argument("--selftest", action="store_true", help="向所有通道发测试消息")
    ap.add_argument("--chat", metavar="问题", help="用 AI 就最近邮件提问（本地，不推送）")
    ap.add_argument("--dry-run", action="store_true", help="只打印，不推送")
    ap.add_argument("--interval", type=int, default=None, help="轮询间隔秒")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    setup_logging(args.verbose)
    cfg = load_config(Path(args.config))
    state = load_state()
    pushers = notifiers.build_notifiers(cfg)
    client = build_ai(cfg)
    if not pushers:
        log.warning("没有启用任何推送通道，邮件只写日志")

    if args.selftest:
        cmd_selftest(cfg, pushers)
        return
    if args.chat:
        cmd_chat(cfg, state, args.chat, client)
        return
    if args.bootstrap:
        cmd_bootstrap(cfg, args.bootstrap)
        return
    if args.once:
        n = cmd_once(cfg, state, pushers, dry_run=args.dry_run, client=client)
        log.info("本轮推送 %d 条", n)
        return

    interval = args.interval or int(cfg.get("poll_interval", 60))
    lock = acquire_lock()
    if lock is None:
        log.warning("已有 mailwatch 实例在运行，退出")
        return
    if client is not None and not state.get("recent"):
        try:
            seed_recent(cfg, state)
        except Exception as e:  # noqa: BLE001
            log.warning("载入历史邮件失败：%s", e)
    if client is not None and (cfg.get("clawbot_chat") or {}).get("enabled"):
        threading.Thread(target=clawbot_chat_loop, args=(cfg, state, client),
                         daemon=True).start()
    log.info("常驻轮询启动，间隔 %d 秒", interval)
    while True:
        try:
            cmd_once(cfg, state, pushers, dry_run=args.dry_run, client=client)
        except Exception as e:
            log.error("本轮出错：%s", e)
        time.sleep(interval)


if __name__ == "__main__":
    main()
