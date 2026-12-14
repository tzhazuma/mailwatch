# -*- coding: utf-8 -*-
"""推送后端：企业微信群机器人 / Server酱 / PushPlus / QQ(OneBot) / 邮件转发 / Bark / 通用Webhook。"""
import json
import logging
import shutil
import smtplib
import ssl
import subprocess
import time
import urllib.parse
import urllib.request
from email.message import EmailMessage

log = logging.getLogger("mailwatch.notify")
UA = {"User-Agent": "mailwatch/1.0"}


def _post(url, payload, headers=None, timeout=15):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    h = dict(UA)
    h["Content-Type"] = "application/json; charset=utf-8"
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=data, headers=h, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read(400).decode("utf-8", "ignore")


def _post_form(url, fields, timeout=15):
    data = urllib.parse.urlencode(fields).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=dict(UA), method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read(400).decode("utf-8", "ignore")


class BaseNotifier:
    name = "base"

    def __init__(self, cfg):
        self.cfg = cfg or {}
        self.levels = None

    def send(self, title, body, level="重要"):
        raise NotImplementedError


def _clip_bytes(text, limit):
    """按 UTF-8 字节截断（企业微信按字节计长，中文 1 字 = 3 字节）。"""
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    return raw[:limit].decode("utf-8", "ignore")


class WeComBot(BaseNotifier):
    """企业微信群机器人（推荐）：群聊 -> 右上角 ... -> 添加群机器人 -> 复制 Webhook 地址。

    官方限制：markdown 最长 4096 字节，text 最长 2048 字节，超长直接报错。
    """
    name = "wecom"

    def send(self, title, body, level="重要"):
        url = self.cfg.get("webhook")
        if not url:
            raise ValueError("wecom.webhook 未配置")
        content = f"### {title}\n{body}"
        if len(content.encode("utf-8")) > 4000:
            payload = {"msgtype": "text", "text": {"content": _clip_bytes(content, 2000)}}
        else:
            payload = {"msgtype": "markdown", "markdown": {"content": content}}
        return _post(url, payload)


class ServerChan(BaseNotifier):
    """Server酱 Turbo：微信扫码绑定后获得 SendKey，推送到微信服务号。"""
    name = "serverchan"

    def send(self, title, body, level="重要"):
        key = self.cfg.get("sendkey")
        if not key:
            raise ValueError("serverchan.sendkey 未配置")
        return _post_form(f"https://sctapi.ftqq.com/{key}.send",
                          {"title": title[:30], "desp": body})


class PushPlus(BaseNotifier):
    """PushPlus：微信扫码关注公众号拿 token。

    channel 可选：wechat(公众号，默认) / clawbot(微信ClawBot) / cmcc(中国移动新消息)
    / qq(QQ官方机器人) / cp(企业微信应用) / mail / webhook / app / extension。
    微信 ClawBot 渠道受微信限制：绑定后要先主动发一条消息，每下发 10 条、
    每 24 小时都要再主动发一条，否则后续消息发不到。
    """
    name = "pushplus"

    def __init__(self, cfg):
        super().__init__(cfg)
        self.sent = 0

    def send(self, title, body, level="重要"):
        token = self.cfg.get("token")
        if not token:
            raise ValueError("pushplus.token 未配置")
        channel = self.cfg.get("channel", "wechat")
        payload = {"token": token, "title": title[:40], "content": body,
                   "template": self.cfg.get("template", "txt"), "channel": channel}
        if self.cfg.get("topic"):
            payload["topic"] = self.cfg["topic"]
        if self.cfg.get("option"):
            payload["option"] = self.cfg["option"]
        if self.cfg.get("to"):
            payload["to"] = self.cfg["to"]
        result = _post(self.cfg.get("base_url", "https://www.pushplus.plus/send"), payload)
        self.sent += 1
        if channel == "clawbot" and self.sent % 10 == 0:
            log.warning("微信ClawBot已累计下发 %d 条：微信规定每 10 条、每 24 小时需要你"
                        "在微信里主动给 ClawBot 发一条消息，否则后续消息发不到", self.sent)
        return result


class OneBotQQ(BaseNotifier):
    """QQ：通过 NapCatQQ / Lagrange / go-cqhttp 的 OneBot v11 HTTP 接口发私聊或群消息。

    需要本机或局域网运行机器人框架，开启 http 端口（默认 3000）。
    """
    name = "qq_onebot"

    def send(self, title, body, level="重要"):
        base = (self.cfg.get("base_url") or "http://127.0.0.1:3000").rstrip("/")
        text = f"{title}\n{body}"
        if self.cfg.get("group_id"):
            path, payload = "/send_group_msg", {"group_id": int(self.cfg["group_id"]), "message": text}
        elif self.cfg.get("user_id"):
            path, payload = "/send_private_msg", {"user_id": int(self.cfg["user_id"]), "message": text}
        else:
            raise ValueError("qq_onebot 需要 user_id 或 group_id")
        headers = {}
        if self.cfg.get("access_token"):
            headers["Authorization"] = f"Bearer {self.cfg['access_token']}"
        return _post(base + path, payload, headers=headers)


class EmailForward(BaseNotifier):
    """邮件转发：转发到 QQ 邮箱 / 微信绑定的邮箱，配合 QQ 消息提醒或 QQ邮箱提醒公众号。

    发信走 smtp.shanghaitech.edu.cn:465（客户端专用密码）。
    """
    name = "email"

    def __init__(self, cfg, mail_cfg):
        super().__init__(cfg)
        self.mail_cfg = mail_cfg

    def send(self, title, body, level="重要"):
        to = self.cfg.get("to")
        if not to:
            raise ValueError("email.to 未配置")
        m = self.mail_cfg
        msg = EmailMessage()
        msg["Subject"] = title
        msg["From"] = m["address"]
        msg["To"] = ", ".join(to) if isinstance(to, list) else to
        msg.set_content(body)
        ctx = ssl.create_default_context()
        with smtplib.SMTP_SSL(m.get("smtp_host", "smtp.shanghaitech.edu.cn"),
                              int(m.get("smtp_port", 465)), context=ctx, timeout=25) as s:
            s.login(m["address"], m["password"])
            s.send_message(msg)
        return 250, "sent"


class OpenClawCLI(BaseNotifier):
    """自建 OpenClaw + 微信 ClawBot 官方插件：调用本机 `openclaw message send`。

    前置：npm i -g openclaw；npx -y @tencent-weixin/openclaw-weixin-cli install；
    openclaw channels login --channel openclaw-weixin 扫码；openclaw gateway restart。
    微信 iLink 要求主动消息带 context_token，所以必须先在微信里给 ClawBot
    发过一条消息；票据失效后同样需要再发一条刷新。
    """
    name = "openclaw"

    def send(self, title, body, level="重要"):
        exe = self.cfg.get("command", "openclaw")
        if not shutil.which(exe) and not self.cfg.get("allow_missing"):
            raise ValueError(f"找不到 {exe}，请先安装 OpenClaw 并加入 PATH")
        cmd = [exe, "message", "send",
               "--channel", self.cfg.get("channel", "openclaw-weixin"),
               "--message", f"{title}\n{body}"]
        if self.cfg.get("target"):
            cmd += ["--target", str(self.cfg["target"])]
        if self.cfg.get("account"):
            cmd += ["--account", str(self.cfg["account"])]
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=int(self.cfg.get("timeout", 60)),
                              encoding="utf-8", errors="ignore")
        if proc.returncode != 0:
            raise RuntimeError(f"openclaw 退出码 {proc.returncode}: "
                               f"{(proc.stderr or proc.stdout).strip()[:300]}")
        return 0, (proc.stdout or "").strip()[:300]


class PushPlusOpen:
    """pushplus 开放接口：读取用户发给微信 ClawBot 的消息，实现双向对话。

    需在 pushplus 个人中心「开发设置」里开启开放接口、配置 secretKey 并把本机公网 IP
    加入安全 IP 列表。AccessKey 有效期约 2 小时，这里按 expiresIn 自动刷新。
    """
    BASE = "https://www.pushplus.plus/api"

    def __init__(self, token, secret_key, timeout=20):
        self.token = token
        self.secret_key = secret_key
        self.timeout = timeout
        self.access_key = None
        self.expire_at = 0

    def _key(self):
        if self.access_key and time.time() < self.expire_at - 120:
            return self.access_key
        _, body = _post(f"{self.BASE}/common/openApi/getAccessKey",
                        {"token": self.token, "secretKey": self.secret_key},
                        timeout=self.timeout)
        data = json.loads(body)
        if data.get("code") != 200:
            raise RuntimeError(f"获取 AccessKey 失败：{data.get('msg')}")
        self.access_key = data["data"]["accessKey"]
        self.expire_at = time.time() + int(data["data"].get("expiresIn", 7200))
        return self.access_key

    def clawbot_messages(self):
        """返回用户在微信 ClawBot 里发来的文字消息列表。"""
        req = urllib.request.Request(f"{self.BASE}/open/clawBot/getMsg",
                                     headers={"access-key": self._key(), **UA})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            data = json.loads(r.read().decode("utf-8", "ignore"))
        if data.get("code") != 200:
            raise RuntimeError(f"读取 ClawBot 消息失败：{data.get('msg')}")
        return [m.get("text", "") for m in (data.get("data") or []) if m.get("text")]


class Bark(BaseNotifier):
    """Bark（iOS）：App 内获取设备 key。"""
    name = "bark"

    def send(self, title, body, level="重要"):
        key = self.cfg.get("key")
        if not key:
            raise ValueError("bark.key 未配置")
        base = (self.cfg.get("base_url") or "https://api.day.app").rstrip("/")
        return _post(f"{base}/{key}", {"title": title[:60], "body": body[:600],
                                       "group": "邮件提醒"})


class GenericWebhook(BaseNotifier):
    """通用 JSON Webhook，方便对接自建服务 / 飞书 / 钉钉等。"""
    name = "webhook"

    def send(self, title, body, level="重要"):
        url = self.cfg.get("url")
        if not url:
            raise ValueError("webhook.url 未配置")
        return _post(url, {"title": title, "body": body, "level": level},
                     headers=self.cfg.get("headers"))


REGISTRY = {
    "wecom": WeComBot,
    "serverchan": ServerChan,
    "pushplus": PushPlus,
    "openclaw": OpenClawCLI,
    "qq_onebot": OneBotQQ,
    "bark": Bark,
    "webhook": GenericWebhook,
}


def build_notifiers(cfg):
    """根据配置构造已启用的推送器列表。

    每个通道可配 "levels": ["紧急"] 只接收指定级别的提醒（微信 ClawBot 有
    每 10 条需主动对话的限制，建议只给它推紧急消息）。
    """
    out = []
    mail_cfg = cfg.get("mail", {})
    for name, ncfg in (cfg.get("notify") or {}).items():
        if not isinstance(ncfg, dict) or not ncfg.get("enabled"):
            continue
        if name == "email":
            p = EmailForward(ncfg, mail_cfg)
        elif name.startswith("pushplus"):
            # 允许 pushplus / pushplus_clawbot 等多个实例，各用不同 channel
            p = PushPlus(ncfg)
            p.name = name
        elif name in REGISTRY:
            p = REGISTRY[name](ncfg)
        else:
            log.warning("未知推送通道：%s", name)
            continue
        p.levels = ncfg.get("levels") or None
        out.append(p)
    return out
