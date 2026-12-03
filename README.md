<div align="center">

# ⏰ codex-goal-timer

**给 codex 一个时间和一句话，到点它自己开工。**

把 `/goal` 从"你要坐在终端前盯着"变成"你睡觉，它干活"。

[![Python](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/platform-macOS-000000?logo=apple&logoColor=white)](#-平台说明)
[![Dependencies](https://img.shields.io/badge/dependencies-0-brightgreen)](#-零依赖)
[![Protocol](https://img.shields.io/badge/wire-JSON--RPC%20%2F%20app--server-6f42c1)](docs/protocol.md)
[![License](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

</div>

---

```console
$ codex_goal_timer.py schedule --delay 3h \
    --goal "把这个仓库的 p99 延迟降到 20ms 以内，允许改架构" \
    --cwd ~/repo/my-service

{
  "ok": true,
  "job": {
    "id": 1,
    "target": 1796261802.4,   # 3 小时后
    "status": "waiting",
    "cwd": "/Users/you/repo/my-service"
  }
}
```

然后你合上电脑（或者不关），到点它自己建线程、挂 `/goal`、起第一轮 turn，
之后按 goal 的续跑机制往目标推进。早上起来 `status` 一看就知道跑到哪了。

---

## 📑 目录

- [为什么要这个工具](#-为什么要这个工具)
- [它是怎么工作的](#-它是怎么工作的)
- [快速开始](#-快速开始)
- [桌面入口](#-桌面入口)
- [命令一览](#-命令一览)
- [单 app-server：为什么重要](#-单-app-server为什么重要)
- [故障排查](#-故障排查)
- [设计取舍](#-设计取舍)
- [路线图](#-路线图)
- [平台说明](#-平台说明)
- [License](#-license)

---

## 💡 为什么要这个工具

`/goal` 是 codex 里唯一能让 agent **跨轮次持续追一个目标**的机制：设了 goal 之后，
它不会因为一轮结束就把任务缩小成"能现在做完的那点事"，而是每轮结束都继续往真正的
终点推。这非常适合 overnight 的长任务：性能优化、大规模重构、把一条测试从红跑绿。

问题是它只有两个入口：

| 入口 | 能用吗 | 说明 |
| --- | --- | --- |
| TUI 斜杠命令 | 需要人 | `Usage: /goal [<objective>\|clear\|edit\|pause\|resume]`，得有人在终端里敲 |
| `codex exec` | ❌ | 帮助里没有 goal 相关参数；`exec "/goal ..."` 只会变成一句普通用户文本 |
| `codex queue` | ❌ | 同上，只是把消息塞进队列，不当命令解析 |
| **app-server JSON-RPC** | ✅ | `thread/goal/set` / `get` / `clear`，纯脚本可达 |

于是有两条歪路：

1. **驱动真 TUI 往 pty 里注入按键**——macOS 上 `System Events` 要辅助功能授权，
   默认没有 `tmux`，Terminal 的 `do script` 只能开新 tab，而且你根本不知道它有没有
   停在"信任这个目录?"的对话框上。
2. **用 `codex exec` 假装设了 goal**——它真的不是 goal，第二轮就忘了。

这个工具走第三条路：直接说 app-server 的 JSON-RPC，不碰终端、不碰按键、不靠猜。

## 🔧 它是怎么工作的

```mermaid
flowchart LR
    subgraph 你
      CLI["codex_goal_timer.py<br/>schedule / resume / status"]
      GUI["桌面快捷方式<br/>时间 + 目标 + 目录"]
    end

    subgraph 常驻 server
      S["unix socket<br/>~/.codex-goal/bridge.sock"]
      Q["任务队列<br/>state.json"]
      T["到点触发"]
    end

    AS["codex app-server<br/>(唯一 auth 持有者)"]
    C["codex 线程<br/>goal = 你的目标"]

    GUI --> CLI --> S --> Q --> T
    T -->|initialize| AS
    AS -->|thread/start 或 thread/resume| C
    AS -->|thread/goal/set| C
    AS -->|turn/start| C
    C -.->|跨轮次续跑| C
```

一次触发就是四步 RPC：

```
initialize
  → thread/start  {cwd, approvalPolicy: "never", sandbox: "danger-full-access"}
  → thread/goal/set {threadId, objective, origin: "user", status: "active"}
  → turn/start    {threadId, input: [{type: "text", text: "开始执行目标…"}]}
```

恢复一个被标成 `blocked` 的 goal 就是把第一步换成 `thread/resume`，后三步不变。

## 🚀 快速开始

```bash
git clone https://github.com/<you>/codex-goal-timer.git
cd codex-goal-timer
chmod +x codex_goal_timer.py
```

**零依赖**，不用 `pip install`，不需要虚拟环境，`python3` 能跑就行。

```bash
# 3 小时后开工
python3 codex_goal_timer.py schedule --delay 3h \
    --goal "继续优化这个仓库，目标是把吞吐提到基线的 1.2 倍，允许改架构" \
    --cwd ~/repo/my-service

# 明天早上 9 点开工
python3 codex_goal_timer.py schedule --at "2026-12-04 09:00" \
    --goal "把 CI 里所有 flaky 测试定位并修掉" --cwd ~/repo/my-service

# 看进展
python3 codex_goal_timer.py status

# 不想等了
python3 codex_goal_timer.py cancel
```

`--delay` 接受 `3h` / `90m` / `45`（秒）/ `2d`。目标时间和 `tokens_used` 都是从
codex 自己的 `goals_1.sqlite` 里读的，不靠工具自己记。

## 🖱 桌面入口

```bash
./install-desktop-shortcut.sh
```

桌面出现 `Codex Goal Timer.command`，双击依次填：

| 弹窗 | 例子 | 说明 |
| --- | --- | --- |
| 时间 | `3h` 或 `2026-12-04 09:00` | 相对/绝对都行 |
| 目标 | `把 p99 延迟压到 20ms` | 等价于 TUI 里 `/goal` 后面那段 |
| 目录 | `~/repo/my-service` | 用 `CODEX_GOAL_DEFAULT_CWD` 改默认值 |

提交后弹通知，任务进同一个常驻 server 的队列。

## 🧾 命令一览

| 命令 | 干什么 |
| --- | --- |
| `schedule --delay/--at --goal --cwd` | 排一个定时任务 |
| `resume <thread-id> --goal` | 恢复已有线程（goal 被标 `blocked`、机器重启、server 崩了都靠它） |
| `status` | 当前活动任务 + 最近 10 个任务 + sqlite 里的 goal 状态 + server 是否活着 |
| `cancel` | 取消所有**排队中**的任务（已在跑的 turn 要去线程里停） |
| `smoke` | 协议自检：在 scratch 目录建线程、设/读/清 goal，**不碰业务仓库** |
| `serve` | 前台跑 server，调试用；平时由客户端自动拉起 |

状态文件都在 `~/.codex-goal/`（`CODEX_GOAL_STATE_DIR` 可覆盖）：

| 文件 | 内容 |
| --- | --- |
| `state.json` | 任务队列：时间、目标、线程 id、结果 |
| `server.log` | server 与 app-server 的全部往返 |
| `bridge.sock` | 客户端 ↔ server 的 unix socket（0600） |

## 🛡 单 app-server：为什么重要

所有命令都发给**一个常驻 server**，由它独占一个 app-server。客户端从不自己起
app-server，因为它踩过一个很贵的坑：

> OAuth 的 refresh token 是**单次使用**的。当两个 codex 进程同时刷新，一个成功并轮转
> 了 token，另一个拿着废票去换，就会得到
>
> ```
> Your access token could not be refreshed because your refresh token was already used.
> Please log out and sign in again.
> ```
>
> 此时 `codex login status` 仍然显示 `Logged in using ChatGPT`——它只看文件里有没有
> token，不校验有效期。真正发生的是：turn 在 5 秒内以 `unauthorized` 结束，
> `tokens_used = 0`，goal runtime 按规则把 goal 标成 `blocked`。

一个 server、一个 app-server、一条刷新链，就不会互相踩。

## 🩺 故障排查

<details>
<summary><b>goal 显示 blocked，tokens_used = 0</b></summary>

先看那条线程的 rollout：

```bash
grep -o '"error":{[^}]*}' ~/.codex/sessions/<date>/rollout-*-<thread-id>.jsonl | tail -1
```

如果是 `unauthorized` / `refresh token was already used`：
`codex login` 重新登录，然后

```bash
python3 codex_goal_timer.py resume <thread-id> --goal "<原目标>" --cwd <目录>
```
</details>

<details>
<summary><b>thread ... already has an active writer</b></summary>

有另一个还没退出的 app-server 占着这条线程的写锁。找出并结束它：

```bash
ps -Ao pid,etime,command | grep "app-server" | grep -v grep
kill <pid>
```

这也是"单 app-server"设计要解决的问题。
</details>

<details>
<summary><b>status 里 server_alive: false</b></summary>

server 挂了，turn 会随之中断，但 goal 状态在 sqlite 里不会丢。直接再跑一次
`status`（会自动拉起 server），然后 `resume` 那条线程。
</details>

<details>
<summary><b>机器睡了，到点没跑</b></summary>

定时按墙钟算：睡着不跑，唤醒后立刻补跑。要它整晚不睡，用
`caffeinate -i -s <命令>` 包一层，但这只挡 AC 下的空闲睡眠，合盖依然会睡。
</details>

## ⚖️ 设计取舍

| 选择 | 为什么不选另一个 |
| --- | --- |
| app-server JSON-RPC | 比 pty 注入稳：无窗口、无授权弹窗、无按键竞态，日志是结构化 JSON |
| 自建 unix socket | codex 的 `app-server proxy` 目前接不通旧版 managed daemon（0.166），自建更可控 |
| `approvalPolicy: never` + `danger-full-access` | 定时任务没人点同意；要自主跑就得这样，只读场景可传 `--sandbox read-only` |
| 状态读 `goals_1.sqlite` | 不重复造轮子，goal 的真相只在 codex 那边 |
| 单文件、零依赖 | 这东西要能 `curl` 下来就用；依赖一多就没人 fork 了 |

## 🗺 路线图

- [x] app-server 协议打通（`thread/start` / `goal/set` / `turn/start`）
- [x] 定时队列 + 单 app-server 常驻
- [x] 桌面入口（时间 + 目标 + 目录）
- [x] 恢复 `blocked` 线程
- [ ] `--repeat`（每天定时跑同一个目标，比如夜间回归）
- [ ] goal 结束的 webhook / 通知（Slack、飞书、邮件）
- [ ] Linux 支持（去 macOS 化，`caffeinate` 换 `systemd-inhibit`）
- [ ] 一个 `codex` 插件/命令形式，而不是独立 CLI

## 🖥 平台说明

macOS 上验证过；协议层（`codex app-server` + JSON-RPC）是跨平台的，代码里只有
`codex` 可执行文件的默认路径和 `caffeinate` 是 macOS 味。Linux 上把这两处换掉即可用。

## 📄 License

[MIT](LICENSE) · 欢迎 issue 和 PR，尤其是"goal 在什么情况下会被误标成 blocked"的真实案例。
