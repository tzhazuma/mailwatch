# -*- coding: utf-8 -*-
"""AI 分析：OpenAI 兼容接口。

OpenCode Zen Go 网关要求每个请求带 `x-opencode-session` 头（每个会话一个稳定 ID），
缺失会返回 400 MissingSessionID，所以这里默认带上；头名和值都可在配置里改。
"""
import json
import logging
import urllib.error
import urllib.request

log = logging.getLogger("mailwatch.ai")

SUMMARY_SYSTEM = (
    "你是校园邮件助手。用户会给你一封邮件的标题、发件人、正文片段和已抽取的截止日期。"
    "请用中文输出三行以内：\n"
    "1) 一句话说明这封邮件在说什么；\n"
    "2) 需要用户做什么（报名/预约/提交/仅通知，没有就写“无需操作”）；\n"
    "3) 关键时间（没有就写“未提及”）。\n"
    "不要编造正文里没有的信息，不要输出多余寒暄。"
)

CHAT_SYSTEM = (
    "你是用户的邮件助手，可以通过微信 ClawBot 与用户对话。"
    "下面是用户邮箱最近收到的邮件列表（时间、标题、发件人、分类、截止日期、报名链接）。"
    "请根据这些邮件回答用户的问题，用中文，简洁直接，不超过 200 字。"
    "如果邮件列表里没有相关信息，就直说没有，不要编造。"
)


class AIError(Exception):
    pass


class AIClient:
    def __init__(self, cfg):
        self.cfg = cfg or {}
        self.base_url = (self.cfg.get("base_url") or "https://opencode.ai/zen/go/v1").rstrip("/")
        self.api_key = self.cfg.get("api_key") or ""
        self.model = self.cfg.get("model") or "deepseek-v4.1-flash"
        self.session_id = self.cfg.get("session_id") or ""
        self.session_header = self.cfg.get("session_header") or "x-opencode-session"
        self.timeout = int(self.cfg.get("timeout", 60))
        self.max_tokens = int(self.cfg.get("max_tokens", 600))

    def _headers(self):
        h = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "mailwatch/1.0",
        }
        if self.api_key:
            h["Authorization"] = f"Bearer {self.api_key}"
        if self.session_id:
            h[self.session_header] = self.session_id
        extra = self.cfg.get("headers") or {}
        h.update({str(k): str(v) for k, v in extra.items()})
        return h

    def chat(self, messages, max_tokens=None, temperature=0.3):
        if not self.api_key:
            raise AIError("ai.api_key 未配置")
        payload = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens or self.max_tokens,
            "temperature": temperature,
            "stream": False,
        }
        url = f"{self.base_url}/chat/completions"
        req = urllib.request.Request(
            url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=self._headers(), method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                raw = r.read().decode("utf-8", "ignore")
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "ignore")[:400]
            raise AIError(f"HTTP {e.code}: {body}") from e
        except Exception as e:
            raise AIError(f"请求失败: {e}") from e
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            raise AIError(f"响应不是 JSON: {raw[:200]}")
        choices = data.get("choices") or []
        if not choices:
            raise AIError(f"响应无 choices: {raw[:200]}")
        msg = choices[0].get("message") or {}
        content = (msg.get("content") or "").strip()
        if not content:
            content = (msg.get("reasoning_content") or "").strip()
        if not content:
            raise AIError("模型返回空内容")
        return content

    def summarize_email(self, info):
        parts = [
            f"标题：{info['subject']}",
            f"发件人：{info['sender_name'] or info['sender_addr']}",
            f"时间：{info['date']:%Y-%m-%d %H:%M}",
            f"分类：{'/'.join(info['categories']) or '未分类'}",
        ]
        if info.get("deadline"):
            tag = "截止" if info["deadline_confident"] else "文中日期（疑似截止）"
            parts.append(f"{tag}：{info['deadline']:%Y-%m-%d %H:%M}")
        if info.get("links"):
            parts.append("链接：" + " ".join(info["links"]))
        body = (info.get("body") or "")[:1500]
        parts.append("正文片段：\n" + body)
        return self.chat([{"role": "system", "content": SUMMARY_SYSTEM},
                          {"role": "user", "content": "\n".join(parts)}])

    def answer(self, question, context):
        return self.chat([
            {"role": "system", "content": CHAT_SYSTEM + "\n\n最近邮件：\n" + context},
            {"role": "user", "content": question},
        ])


def build_context(recent, limit=25):
    """把最近邮件记录拼成给模型的上下文。"""
    lines = []
    for r in recent[-limit:]:
        line = f"- [{r.get('date', '')}] {r.get('subject', '')}（{r.get('sender', '')}）"
        cats = r.get("categories") or []
        if cats:
            line += f" 分类:{'/'.join(cats)}"
        if r.get("deadline"):
            line += f" 截止:{r['deadline']}"
        if r.get("links"):
            line += f" 链接:{r['links'][0]}"
        if r.get("ai"):
            line += f" 摘要:{r['ai']}"
        lines.append(line)
    return "\n".join(lines) if lines else "（暂无邮件记录）"
