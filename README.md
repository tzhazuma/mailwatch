# mailwatch — 上科大邮箱自动收取 / 分析 / 微信·QQ 提醒

监控 `<你的邮箱地址>` 收件箱，新邮件到达后自动分类，
对**报名 / 截止**类邮件实时推送到微信或 QQ。

## 邮箱服务器（学校官方配置）

| 协议 | 服务器 | 端口 | 加密 |
| --- | --- | --- | --- |
| IMAP（收） | imap.shanghaitech.edu.cn | 993 | SSL/TLS |
| SMTP（发） | smtp.shanghaitech.edu.cn | 465 | SSL/TLS |

用户名填完整邮箱地址，密码填**客户端专用密码**（网页登录密码在客户端不可用）。
该邮箱为 Coremail 系统，不支持 IMAP IDLE，所以本程序用轮询（默认 60 秒）。

## 快速开始

1. 复制配置模板：`cp config.example.json config.json`
2. 编辑 `config.json`：填邮箱地址与客户端专用密码，按需启用 `notify` 里的通道
3. `python mailwatch.py --selftest` 验证推送通道
4. `python mailwatch.py` 常驻轮询；Windows 下可把启动脚本放进「启动」文件夹实现开机自启

## 运行

```bat
python mailwatch.py --once          :: 检查一次新邮件
python mailwatch.py --bootstrap 7   :: 回溯分析最近 7 天（只打印，不推送）
python mailwatch.py --selftest      :: 向所有已启用通道发测试消息
python mailwatch.py                 :: 常驻轮询（默认 60 秒）
```

日志：`mailwatch.log`；状态：`state.json`（记录已处理到的 UID，避免重复提醒）。
首次运行只记录基线，不推送历史邮件。

## AI 分析与 ClawBot 对话

`ai.py` 通过 OpenAI 兼容接口调用大模型，两处用到它：

- **提醒摘要**：对 `ai.summary_levels` 指定级别（默认紧急、重要）的邮件生成三行摘要
  （邮件在说什么 / 需要你做什么 / 关键时间），附在推送内容里。
- **问答**：`python mailwatch.py --chat "最近有哪些报名邮件？"` 就最近邮件提问，
  首次运行会先把最近 7 天的邮件载入 `state.json` 的 `recent` 字段作为上下文。

配置示例：

```json
"ai": {
  "enabled": true,
  "base_url": "https://opencode.ai/zen/go/v1",
  "api_key": "你的 API Key",
  "model": "deepseek-v4.1-flash",
  "session_id": "每个会话一个稳定的 UUID",
  "session_header": "x-opencode-session"
}
```

**请求头要求**：OpenCode Zen Go 网关要求每个请求带 `x-opencode-session` 头（每个会话一个
稳定 ID，用于路由和 prompt 缓存），缺失会返回 `400 MissingSessionID`。头名和值都可以在
配置里改，其他网关用 `headers` 字段追加自定义头即可。

### 让 ClawBot 能对话

`clawbot_chat.enabled` 打开后，程序每 20 秒调用 pushplus 开放接口
`GET /api/open/clawBot/getMsg` 读取你在微信里发给 ClawBot 的消息，交给 AI 结合最近邮件
回答，再用 `pushplus_clawbot` 渠道推回去。

前置条件（在 pushplus 个人中心 → 开发设置）：

1. 开启「开放接口」；
2. 记下 SecretKey，填到 `clawbot_chat.secret_key`；
3. 把本机公网 IP 加进「安全 IP 地址」（家里宽带 IP 变了要重新加）。

AccessKey 有效期约 2 小时，程序按返回的 `expiresIn` 自动刷新。

## 分析规则

- 分类关键词见 `analyzer.py` 的 `RULES`：报名 / 截止（权重 3）、学业 / 验证码（权重 2）、
  讲座活动 / 行政（权重 1）。
- 英文词只在标题按词边界匹配；正文只认「报名通道 / 报名截止 / 名额有限」这类强短语，
  避免英文邮件正文和「感谢你报名」造成误报。
- 截止日期：正则抽日期，日期附近 45 字符内出现「截止/之前/DDL/逾期」才标为**可信截止**，
  否则标为「文中日期（疑似截止）」。
- 级别：`紧急` = 报名类且日期在 2 天内，或截止类且可信截止在 3 天内；`重要` = 权重 ≥ 2；
  `普通` = 讲座/行政。
- `config.json` 的 `watch.min_level`（默认 2）和 `watch.categories` 控制推送范围。

## 接入微信 / QQ

在 `config.json` 的 `notify` 中把对应通道 `enabled` 改成 `true` 并填参数，然后
`python mailwatch.py --selftest` 验证。pushplus 支持同时挂多个渠道，键名以 `pushplus`
开头即可（如 `pushplus`、`pushplus_clawbot`、`pushplus_qq`），各自用不同的 `channel`。
注意 pushplus 要求账号先完成实名认证才能调用发送接口。

### 微信

1. **企业微信群机器人（推荐，官方、最快）**
   - 手机企业微信建一个只有自己的群 → 右上角 `···` → 添加群机器人 → 复制 Webhook 地址。
   - 配置：`"wecom": {"enabled": true, "webhook": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=..."}`
   - 消息以 Markdown 形式推送到企业微信，手机会收到通知。官方限制：markdown ≤ 4096 字节、
     text ≤ 2048 字节，程序已按字节截断。
2. **微信 ClawBot（官方插件，仍在可用）**
   - 微信 8.0.70+「我 → 设置 → 插件」里有官方 ClawBot 插件，腾讯自己维护
     `@tencent-weixin/openclaw-weixin`，OpenClaw 官方文档和 pushplus（2026-09 仍在更新）
     都还在支持。
   - **路线 A：pushplus 代推（不用装 OpenClaw，最省事）**
     - pushplus 个人中心 → 渠道配置 → 微信 ClawBot → 立即绑定 → 微信扫码 →
       在微信里主动给 ClawBot 发一条消息 → 状态变成「已激活」。
     - 配置：`"pushplus_clawbot": {"enabled": true, "token": "你的token", "channel": "clawbot", "template": "txt", "levels": ["紧急"]}`
   - **路线 B：自建 OpenClaw**
     - `npm i -g openclaw` → `npx -y @tencent-weixin/openclaw-weixin-cli install` →
       `openclaw channels login --channel openclaw-weixin` 扫码 → `openclaw gateway restart`。
     - 配置：`"openclaw": {"enabled": true, "channel": "openclaw-weixin", "target": "..."}`，
       程序会调用 `openclaw message send` 主动发消息。
   - **微信的硬限制（两条路线都适用）**：一个微信号只能绑一个 ClawBot；绑定后必须先在微信里
     主动发一条消息才能下发；**每下发 10 条、每 24 小时都要再主动发一条**，否则后续消息
     发不到（微信 iLink 要求主动消息带 context_token）。所以配置里默认只让它推「紧急」。
3. **Server酱**：微信扫码登录 <https://sct.ftqq.com> 拿 SendKey。
   - `"serverchan": {"enabled": true, "sendkey": "SCT..."}`
4. **PushPlus 公众号**：微信关注公众号拿 token。
   - `"pushplus": {"enabled": true, "token": "...", "channel": "wechat"}`（默认渠道，不填 `channel` 也是它）

### QQ

1. **pushplus QQ 官方机器人渠道（零风险）**
   - pushplus 个人中心 → 渠道配置 → QQ 机器人绑定，`"pushplus_qq": {"channel": "qq"}`
     发给自己，填 `option` 发到 QQ 群。
2. **邮件转发 + QQ 消息提醒（零风险，推荐先用这个）**
   - 把 `notify.email.to` 改成你的 QQ 邮箱（如 `你的QQ号@qq.com`）。
   - QQ 邮箱网页版 → 设置 → 提醒服务 → 开启「QQ 消息提醒」；想同时推微信就再绑定
     「QQ邮箱提醒」公众号。
3. **QQ 机器人（OneBot v11）**
   - 本机运行 [NapCatQQ](https://github.com/NapNeko/NapCatQQ)（或 Lagrange.Core），
     用一个 QQ 小号登录，开启 HTTP 服务（默认 3000 端口）。
   - 配置：`"qq_onebot": {"enabled": true, "base_url": "http://127.0.0.1:3000", "user_id": 你的QQ号, "access_token": "..."}`
   - 用 `group_id` 替代 `user_id` 可发到群。属于非官方协议，小号有封禁风险。

### 按级别分流

任何通道都可以加 `"levels": ["紧急"]`，只接收指定级别的提醒。微信 ClawBot 有 10 条配额，
建议只推紧急；重要和普通走企业微信或邮件。

### 其他

`bark`（iOS）和 `webhook`（通用 JSON，可接飞书/钉钉/自建服务）也已内置。

## 安全提示

`config.json` 里保存了邮箱客户端专用密码和各推送渠道的 token 明文，请勿提交到任何
代码仓库或共享目录（仓库已用 `.gitignore` 忽略它）。如泄露，到邮箱网页版
【设置 → 安全设置 → 客户端专用密码】删除并重新生成，pushplus token 可在个人中心更换。
