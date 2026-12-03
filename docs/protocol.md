# app-server 协议速查

本工具只用到 `codex app-server` 的 stdio JSON-RPC（每行一个 JSON 对象）。
字段定义来自 CLI 自带的 schema 导出：

```bash
codex app-server generate-json-schema --out /tmp/codex-schema
# 关心这几个：
#   v2/ThreadStartParams.json
#   v2/ThreadResumeParams.json
#   v2/ThreadGoalSetParams.json
#   v2/TurnStartParams.json
```

## 握手

```json
{"jsonrpc":"2.0","id":1,"method":"initialize",
 "params":{"clientInfo":{"name":"codex-goal-timer","version":"1.0.0"}}}
```

## 建线程

```json
{"jsonrpc":"2.0","id":2,"method":"thread/start",
 "params":{"cwd":"/abs/path","approvalPolicy":"never","sandbox":"danger-full-access"}}
```

`approvalPolicy` ∈ `untrusted | on-request | never`；
`sandbox` ∈ `read-only | workspace-write | danger-full-access`。
返回 `result.thread.id`。

## 恢复线程

```json
{"jsonrpc":"2.0","id":3,"method":"thread/resume",
 "params":{"threadId":"<id>","cwd":"/abs/path","approvalPolicy":"never","sandbox":"danger-full-access"}}
```

线程必须没有别的 app-server 占写锁，否则返回
`thread <id> already has an active writer`。

## 设 / 读 / 清 goal

```json
{"jsonrpc":"2.0","id":4,"method":"thread/goal/set",
 "params":{"threadId":"<id>","objective":"目标文本","origin":"user","status":"active"}}

{"jsonrpc":"2.0","id":5,"method":"thread/goal/get","params":{"threadId":"<id>"}}

{"jsonrpc":"2.0","id":6,"method":"thread/goal/clear","params":{"threadId":"<id>"}}
```

- `origin` ∈ `user | automatic`；缺省来源**不构成用户授权**，所以脚本要显式写 `user`。
- `status` ∈ `active | paused | blocked | usageLimited | budgetLimited | complete`。
  `resume` 就是把状态重新设回 `active`；`usageLimited` / `budgetLimited` 由系统控制，
  不能由 agent 自己改。
- 目标文本也有上限（`goal objective must be at most …`），超长会被拒。

## 起一轮

```json
{"jsonrpc":"2.0","id":7,"method":"turn/start",
 "params":{"threadId":"<id>","input":[{"type":"text","text":"开始执行目标…"}]}}
```

## 通知（server → client）

客户端会收到一些不请自来的消息（没有 `id`），例如：

| 方法 | 含义 |
| --- | --- |
| `thread/goal/updated` | goal 状态变化（含 token 用量） |
| `turn/completed` | 一轮结束，可能带 `error` |
| `warning` | 配置告警（例如被忽略的 config 字段） |

`error.codex_error_info = "unauthorized"` 基本就是登录态问题，见主 README 的故障排查。

## 真相来源

goal 的持久状态在 sqlite：

```
~/.codex/goals_1.sqlite : thread_goals(thread_id, objective, status, tokens_used, …)
```

本工具的 `status` 直接读这张表，不自己记账。

## 线程 rollout（排查用）

```
~/.codex/sessions/YYYY/MM/DD/rollout-<ts>-<thread-id>.jsonl
```

每轮结束是 `event_msg` + `payload.type=task_complete`，`payload.error` 里就是失败原因。
