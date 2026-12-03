#!/usr/bin/env python3
"""codex-goal-timer — 到点给 codex 线程挂 `/goal` 并让它跑起来。

为什么这么做：`/goal` 只存在于 TUI 斜杠命令和 app-server 的
`thread/goal/set|get|clear` 里；`codex exec` / `codex queue` 都不解析它。
所以这里直接说 app-server 的 JSON-RPC，不依赖可见窗口，也不需要注入按键。

单 app-server：一个常驻 server 进程独占一个 codex app-server，所有定时/恢复/查询
都经本地 unix socket 提交给它。这样同一时刻只有一个进程在刷新 OAuth token，
不会出现 "refresh token was already used" 这类互相踩掉的情况。

常用命令
  codex_goal_timer.py schedule --delay 3h --goal "目标文本" [--cwd DIR]
  codex_goal_timer.py schedule --at "2026-12-03 09:00" --goal "目标文本"
  codex_goal_timer.py resume <thread-id> --goal "目标文本"      # 恢复 blocked/中断的 goal
  codex_goal_timer.py status
  codex_goal_timer.py cancel
  codex_goal_timer.py smoke                                     # 协议自检，不碰业务仓库
"""

from __future__ import annotations

import argparse
import json
import os
import select
import socket
import sqlite3
import subprocess
import sys
import time

CODEX_HOME = os.environ.get("CODEX_HOME", os.path.expanduser("~/.codex"))
GOALS_DB = os.path.join(CODEX_HOME, "goals_1.sqlite")
STATE_DIR = os.environ.get("CODEX_GOAL_STATE_DIR", os.path.expanduser("~/.codex-goal"))
SOCK = os.path.join(STATE_DIR, "bridge.sock")
STATE = os.path.join(STATE_DIR, "state.json")
SERVER_LOG = os.path.join(STATE_DIR, "server.log")

DEFAULT_KICKOFF = "开始执行目标：先读仓库文档做归因，再按收益上限选题开工。"


def codex_bin() -> str:
    for cand in (
        os.environ.get("CODEX_BIN"),
        "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
    ):
        if cand and os.path.exists(cand):
            return cand
    found = subprocess.run(["bash", "-lc", "command -v codex"],
                           capture_output=True, text=True).stdout.strip()
    if not found:
        raise SystemExit("找不到 codex 可执行文件，用 CODEX_BIN 环境变量指定")
    return found


def now_str() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


class Log:
    def __init__(self, path: str | None):
        self.path = path
        self.fh = open(path, "a", buffering=1, encoding="utf-8") if path else None

    def __call__(self, msg: str) -> None:
        line = f"[{now_str()}] {msg}"
        if self.fh:
            self.fh.write(line + "\n")
        if not self.fh or sys.stderr.isatty():
            print(line, flush=True)


class AppServer:
    """codex app-server 的最小 JSON-RPC 客户端（stdio，行分隔 JSON）。"""

    def __init__(self, log: Log, cwd: str):
        self.log = log
        self.proc = subprocess.Popen(
            [codex_bin(), "app-server"], cwd=cwd,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        self.buf = b""
        self.next_id = 1

    def _readline(self, timeout: float) -> bytes:
        deadline = time.time() + timeout
        while True:
            nl = self.buf.find(b"\n")
            if nl >= 0:
                line, self.buf = self.buf[:nl], self.buf[nl + 1:]
                return line
            remain = deadline - time.time()
            if remain <= 0:
                raise TimeoutError("app-server 读超时")
            ready, _, _ = select.select([self.proc.stdout], [], [], remain)
            if not ready:
                raise TimeoutError("app-server 读超时")
            chunk = os.read(self.proc.stdout.fileno(), 1 << 16)
            if not chunk:
                raise EOFError("app-server 退出")
            self.buf += chunk

    def _reply_server_request(self, obj: dict) -> None:
        method = obj.get("method")
        self.log(f"  <- 服务端请求 {method}（拒绝；approvalPolicy=never 下不该出现）")
        resp = {"jsonrpc": "2.0", "id": obj["id"],
                "error": {"code": -32601, "message": f"unsupported: {method}"}}
        self.proc.stdin.write((json.dumps(resp) + "\n").encode())
        self.proc.stdin.flush()

    def call(self, method: str, params: dict, timeout: float = 120.0) -> dict:
        rid = self.next_id
        self.next_id += 1
        self.proc.stdin.write((json.dumps(
            {"jsonrpc": "2.0", "id": rid, "method": method, "params": params},
            ensure_ascii=False) + "\n").encode())
        self.proc.stdin.flush()
        deadline = time.time() + timeout
        while True:
            remain = deadline - time.time()
            if remain <= 0:
                raise TimeoutError(f"{method} 超时")
            line = self._readline(remain)
            if not line.strip():
                continue
            obj = json.loads(line)
            if obj.get("id") == rid and "method" not in obj:
                if "error" in obj:
                    raise RuntimeError(f"{method} 失败: {json.dumps(obj['error'], ensure_ascii=False)}")
                return obj.get("result") or {}
            if "method" in obj and "id" in obj:
                self._reply_server_request(obj)
            else:
                name = obj.get("method", "")
                if name.startswith(("thread/goal/", "turn/completed", "error")):
                    self.log(f"  <- {name} {json.dumps(obj.get('params', {}), ensure_ascii=False)[:300]}")

    def initialize(self) -> None:
        self.call("initialize", {"clientInfo": {"name": "codex-goal-timer", "version": "1.0.0"}})

    def start_thread(self, cwd: str, sandbox: str, model: str | None = None) -> str:
        params = {"cwd": cwd, "approvalPolicy": "never", "sandbox": sandbox}
        if model:
            params["model"] = model
        res = self.call("thread/start", params)
        tid = (res.get("thread") or {}).get("id") or res.get("threadId")
        if not tid:
            raise RuntimeError(f"thread/start 没返回线程 id: {json.dumps(res, ensure_ascii=False)[:300]}")
        return tid

    def resume_thread(self, tid: str, cwd: str, sandbox: str) -> dict:
        return self.call("thread/resume", {"threadId": tid, "cwd": cwd,
                                          "approvalPolicy": "never", "sandbox": sandbox})

    def set_goal(self, tid: str, objective: str) -> dict:
        return self.call("thread/goal/set",
                         {"threadId": tid, "objective": objective, "origin": "user", "status": "active"})

    def get_goal(self, tid: str) -> dict:
        return self.call("thread/goal/get", {"threadId": tid})

    def clear_goal(self, tid: str) -> dict:
        return self.call("thread/goal/clear", {"threadId": tid})

    def start_turn(self, tid: str, text: str) -> dict:
        return self.call("turn/start", {"threadId": tid, "input": [{"type": "text", "text": text}]})

    def interrupt_turn(self, tid: str, turn_id: str) -> dict:
        return self.call("turn/interrupt", {"threadId": tid, "turnId": turn_id})

    def pause_goal(self, tid: str, objective: str | None = None) -> dict:
        params = {"threadId": tid, "origin": "user", "status": "paused"}
        if objective:
            params["objective"] = objective
        return self.call("thread/goal/set", params)

    def alive(self) -> bool:
        return self.proc.poll() is None

    def close(self) -> None:
        try:
            self.proc.terminate()
            self.proc.wait(timeout=10)
        except Exception:
            self.proc.kill()


def db_goal(tid: str) -> dict | None:
    try:
        con = sqlite3.connect(f"file:{GOALS_DB}?mode=ro", uri=True, timeout=5)
        try:
            row = con.execute(
                "select objective, status, tokens_used, time_used_seconds, updated_at_ms"
                " from thread_goals where thread_id=?", (tid,)).fetchone()
        finally:
            con.close()
    except sqlite3.Error as exc:
        return {"error": str(exc)}
    if not row:
        return None
    return {"objective": row[0], "status": row[1], "tokens_used": row[2],
            "time_used_seconds": row[3], "updated_at_ms": row[4]}


class Timer:
    """server 侧引擎：排队、到点开会话、盯 goal 状态。"""

    def __init__(self, log: Log):
        self.log = log
        self.state = self._load()
        self.server: AppServer | None = None

    def _load(self) -> dict:
        if os.path.exists(STATE):
            try:
                with open(STATE, encoding="utf-8") as fh:
                    return json.load(fh)
            except json.JSONDecodeError:
                pass
        return {"jobs": [], "active": None, "seq": 0}

    def _save(self) -> None:
        os.makedirs(STATE_DIR, exist_ok=True)
        tmp = STATE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.state, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, STATE)

    def ensure_server(self, cwd: str) -> AppServer:
        if self.server and self.server.alive():
            return self.server
        if self.server:
            self.log("上一个 app-server 已退出，重起")
            self.server.close()
        self.log(f"起 app-server（cwd={cwd}）")
        self.server = AppServer(self.log, cwd=cwd)
        self.server.initialize()
        return self.server

    def apply(self, cmd: dict) -> dict:
        kind = cmd.get("cmd")
        if kind == "schedule":
            self.state["seq"] += 1
            job = {
                "id": self.state["seq"],
                "target": float(cmd.get("target") or time.time()),
                "goal": cmd["goal"],
                "kickoff": cmd.get("kickoff") or DEFAULT_KICKOFF,
                "cwd": cmd.get("cwd") or os.getcwd(),
                "sandbox": cmd.get("sandbox") or "danger-full-access",
                "model": cmd.get("model"),
                "thread": cmd.get("thread"),
                "status": "waiting",
                "created": now_str(),
            }
            self.state["jobs"].append(job)
            self._save()
            when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(job["target"]))
            self.log(f"新任务 #{job['id']}：{when}，cwd={job['cwd']}")
            return {"ok": True, "job": job}
        if kind == "status":
            active = self.state.get("active")
            return {"ok": True,
                    "active": active,
                    "jobs": self.state["jobs"][-10:],
                    "db": db_goal(active["thread"]) if active and active.get("thread") else None,
                    "server_alive": bool(self.server and self.server.alive())}
        if kind == "cancel":
            n = 0
            for job in self.state["jobs"]:
                if job["status"] == "waiting":
                    job["status"] = "cancelled"
                    n += 1
            self._save()
            return {"ok": True, "cancelled": n}
        if kind == "stop":
            # 收尾：打断当前 turn + 把 goal 置 paused（用户明确要求），不再自动续跑。
            active = self.state.get("active") or self.state.get("last_active")
            result: dict = {"ok": True, "stopped": [], "cancelled": 0}
            for job in self.state["jobs"]:
                if job["status"] == "waiting":
                    job["status"] = "cancelled"
                    result["cancelled"] += 1
            if active and active.get("thread"):
                tid = active["thread"]
                try:
                    srv = self.ensure_server(active.get("cwd") or os.getcwd())
                    if active.get("turn_id") and self.state.get("active"):
                        srv.interrupt_turn(tid, active["turn_id"])
                        result["stopped"].append({"thread": tid, "turn": active["turn_id"]})
                    goal = srv.pause_goal(tid, active.get("goal"))
                    result["goal"] = (goal.get("goal") or {}).get("status")
                    active["status"] = "stopped"
                    active["stopped"] = now_str()
                except Exception as exc:  # noqa: BLE001
                    active["status"] = "error"
                    active["error"] = f"{type(exc).__name__}: {exc}"
                    result["ok"] = False
                    result["error"] = active["error"]
                self.state["active"] = None
                self.state["last_active"] = active
            self._save()
            return result
        return {"ok": False, "error": f"unknown cmd {kind}"}

    def tick(self) -> None:
        active = self.state.get("active")
        if active:
            if not (self.server and self.server.alive()):
                active["status"] = "error"
                active["error"] = "app-server 已退出（turn 随之中断）"
                self.log(f"任务 #{active['id']} 失败：app-server 退出")
                self.state["last_active"] = active
                self.state["active"] = None
                self._save()
                return
            row = db_goal(active.get("thread") or "")
            if row and row.get("status") in ("complete", "blocked", "usageLimited", "budgetLimited"):
                active["db"] = row
                active["status"] = row["status"] if row["status"] != "blocked" else "error"
                if row["status"] == "blocked":
                    active["hint"] = ("goal 被标 blocked；若 tokens_used=0 多半是鉴权失败，"
                                      "看该线程 rollout 里 task_complete.error")
                self.log(f"任务 #{active['id']} 结束：{row['status']} tokens={row['tokens_used']}")
                self.state["last_active"] = active
                self.state["active"] = None
                self._save()
            return

        ready = [j for j in self.state["jobs"]
                 if j["status"] == "waiting" and j["target"] <= time.time()]
        if not ready:
            return
        job = ready[0]
        job["status"] = "starting"
        self.state["active"] = job
        self._save()
        try:
            srv = self.ensure_server(job["cwd"])
            tid = job.get("thread")
            if tid:
                srv.resume_thread(tid, job["cwd"], job["sandbox"])
                self.log(f"任务 #{job['id']} 恢复线程 {tid}")
            else:
                tid = srv.start_thread(job["cwd"], job["sandbox"], job.get("model"))
                job["thread"] = tid
                self.log(f"任务 #{job['id']} 新线程 {tid}")
            srv.set_goal(tid, job["goal"])
            row = db_goal(tid)
            if not row or row.get("status") != "active":
                raise RuntimeError(f"goal 没挂上：{json.dumps(row, ensure_ascii=False)}")
            turn = srv.start_turn(tid, job["kickoff"])
            job["turn_id"] = ((turn or {}).get("turn") or {}).get("id")
            job["status"] = "running"
            job["started"] = now_str()
            self.log(f"任务 #{job['id']} 已起 turn {job.get('turn_id')}")
        except Exception as exc:  # noqa: BLE001
            job["status"] = "error"
            job["error"] = f"{type(exc).__name__}: {exc}"
            self.log(f"任务 #{job['id']} 启动失败：{job['error']}")
            self.state["active"] = None
        self._save()

    def close(self) -> None:
        if self.server:
            self.server.close()


def serve_forever(log: Log) -> int:
    os.makedirs(STATE_DIR, exist_ok=True)
    if os.path.exists(SOCK):
        os.unlink(SOCK)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(SOCK)
    os.chmod(SOCK, 0o600)
    listener.listen(8)
    log(f"server 就绪 pid={os.getpid()} sock={SOCK}")
    timer = Timer(log)
    try:
        while True:
            ready, _, _ = select.select([listener], [], [], 1.0)
            if ready:
                conn, _ = listener.accept()
                with conn:
                    conn.settimeout(5)
                    try:
                        data = conn.recv(1 << 20)
                    except socket.timeout:
                        data = b""
                    try:
                        reply = timer.apply(json.loads(data.decode() or "{}"))
                    except Exception as exc:  # noqa: BLE001
                        reply = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
                    conn.sendall((json.dumps(reply, ensure_ascii=False) + "\n").encode())
            timer.tick()
    finally:
        timer.close()
        listener.close()
        try:
            os.unlink(SOCK)
        except FileNotFoundError:
            pass


def bridge_send(cmd: dict, timeout: float = 10.0) -> dict | None:
    if not os.path.exists(SOCK):
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(SOCK)
            sock.sendall((json.dumps(cmd, ensure_ascii=False) + "\n").encode())
            sock.shutdown(socket.SHUT_WR)
            buf = b""
            while not buf.endswith(b"\n"):
                chunk = sock.recv(1 << 20)
                if not chunk:
                    break
                buf += chunk
        return json.loads(buf.decode() or "{}")
    except (FileNotFoundError, ConnectionRefusedError, socket.timeout, ConnectionResetError):
        return None


def ensure_server(timeout: float = 15.0) -> bool:
    if bridge_send({"cmd": "status"}, timeout=2.0) is not None:
        return True
    os.makedirs(STATE_DIR, exist_ok=True)
    subprocess.Popen(
        [sys.executable, os.path.abspath(__file__), "serve"],
        stdin=subprocess.DEVNULL, stdout=open(SERVER_LOG, "a"), stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    deadline = time.time() + timeout
    while time.time() < deadline:
        if bridge_send({"cmd": "status"}, timeout=1.0) is not None:
            return True
        time.sleep(0.4)
    return False


def parse_target(delay: str | None, at: str | None) -> float:
    if at:
        try:
            return float(at)
        except ValueError:
            return time.mktime(time.strptime(at, "%Y-%m-%d %H:%M:%S"))
    raw = (delay or "0").strip().lower()
    mult = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    if raw and raw[-1] in mult:
        return time.time() + float(raw[:-1]) * mult[raw[-1]]
    return time.time() + float(raw)


def cmd_smoke(log: Log) -> int:
    scratch = os.path.join(STATE_DIR, "smoke")
    os.makedirs(scratch, exist_ok=True)
    srv = AppServer(log, cwd=scratch)
    try:
        srv.initialize()
        tid = srv.start_thread(scratch, "read-only")
        log(f"smoke: thread={tid}")
        srv.set_goal(tid, f"SMOKE 协议自检 {int(time.time())}")
        row = db_goal(tid)
        log(f"smoke: sqlite -> {json.dumps(row, ensure_ascii=False)[:300]}")
        srv.clear_goal(tid)
        ok = bool(row) and row.get("status") == "active" and db_goal(tid) is None
        log(f"smoke: {'PASS' if ok else 'FAIL'}")
        return 0 if ok else 1
    finally:
        srv.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="到点给 codex 线程挂 /goal（单 app-server 常驻）")
    sub = ap.add_subparsers(dest="action", required=True)

    p = sub.add_parser("schedule", help="排一个定时任务")
    p.add_argument("--delay", default="3h")
    p.add_argument("--at")
    p.add_argument("--goal", required=True)
    p.add_argument("--kickoff", default=DEFAULT_KICKOFF)
    p.add_argument("--cwd", default=os.getcwd())
    p.add_argument("--sandbox", default="danger-full-access",
                   choices=["read-only", "workspace-write", "danger-full-access"])
    p.add_argument("--model")

    p = sub.add_parser("resume", help="恢复已有线程（重挂 goal 并重新起 turn）")
    p.add_argument("thread")
    p.add_argument("--goal", required=True)
    p.add_argument("--delay", default="0")
    p.add_argument("--kickoff", default=DEFAULT_KICKOFF)
    p.add_argument("--cwd", default=os.getcwd())
    p.add_argument("--sandbox", default="danger-full-access",
                   choices=["read-only", "workspace-write", "danger-full-access"])

    sub.add_parser("status", help="打印任务与 goal 状态")
    sub.add_parser("cancel", help="取消所有排队中的任务")
    sub.add_parser("stop", help="收尾：打断当前 turn 并把 goal 置 paused")
    sub.add_parser("serve", help="前台运行 server（平时由客户端自动拉起）")
    sub.add_parser("smoke", help="协议自检")

    args = ap.parse_args()
    os.makedirs(STATE_DIR, exist_ok=True)

    if args.action == "smoke":
        return cmd_smoke(Log(None))

    if args.action == "serve":
        return serve_forever(Log(SERVER_LOG))

    if args.action == "status":
        if not ensure_server():
            print("server 起不来，看", SERVER_LOG, file=sys.stderr)
            return 1
        reply = bridge_send({"cmd": "status"}) or {}
        print(json.dumps(reply, ensure_ascii=False, indent=2))
        return 0 if reply.get("ok") else 1

    if args.action == "cancel":
        reply = bridge_send({"cmd": "cancel"}) or {"ok": False, "error": "server 没在跑"}
        print(json.dumps(reply, ensure_ascii=False))
        return 0 if reply.get("ok") else 1

    if args.action == "stop":
        reply = bridge_send({"cmd": "stop"}) or {"ok": False, "error": "server 没在跑"}
        print(json.dumps(reply, ensure_ascii=False))
        return 0 if reply.get("ok") else 1

    if not ensure_server():
        print("server 起不来，看", SERVER_LOG, file=sys.stderr)
        return 1
    cmd = {
        "cmd": "schedule",
        "target": parse_target(args.delay, getattr(args, "at", None)),
        "goal": args.goal,
        "kickoff": args.kickoff,
        "cwd": args.cwd,
        "sandbox": args.sandbox,
        "model": getattr(args, "model", None),
    }
    if args.action == "resume":
        cmd["thread"] = args.thread
    reply = bridge_send(cmd) or {"ok": False, "error": "server 没响应"}
    print(json.dumps(reply, ensure_ascii=False, indent=2))
    return 0 if reply.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
