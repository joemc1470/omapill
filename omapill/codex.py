from __future__ import annotations
import asyncio
import json
import os
import sys
from .common import rpc

APPROVAL_METHODS = {"item/commandExecution/requestApproval", "item/fileChange/requestApproval"}

def approval_result(decision):
    return {"decision": "accept" if decision == "allow" else "decline"}

class CodexSession:
    """A small interactive terminal client owning its app-server connection."""
    def __init__(self, cwd, resume=None):
        self.cwd, self.resume = cwd, resume
        self.proc = None
        self.serial = 0
        self.requests = {}
        self.approvals = {}
        self.items = {}
        self.thread = None
        self.turn = None
        self.finished = asyncio.Event()

    async def send(self, message):
        self.proc.stdin.write((json.dumps(message) + "\n").encode())
        await self.proc.stdin.drain()

    async def call(self, method, params):
        self.serial += 1
        identity = self.serial
        future = asyncio.get_running_loop().create_future()
        self.requests[identity] = future
        await self.send({"id": identity, "method": method, "params": params})
        try: return await asyncio.wait_for(future, 30)
        finally: self.requests.pop(identity, None)

    async def approve(self, message):
        identity, params = message["id"], message.get("params", {})
        try:
            details = dict(params)
            details["proposedItem"] = self.items.get(params.get("itemId"), {})
            decision = await rpc("approval.wait", {"provider": "Codex", "session": params.get("threadId", self.thread),
                "cwd": params.get("cwd", self.cwd), "title": message["method"].split("/")[1], "details": details}, timeout=305)
        except asyncio.CancelledError:
            return
        except Exception:
            print("\nApproval bridge unavailable; request denied.", file=sys.stderr)
            decision = "deny"
        # A resolution notification invalidates this request immediately.
        if identity in self.approvals and self.proc.returncode is None:
            await self.send({"id": identity, "result": approval_result(decision)})
        self.approvals.pop(identity, None)

    async def reader(self):
        try:
            async for line in self.proc.stdout:
                message = json.loads(line)
                if "method" not in message:
                    future = self.requests.get(message.get("id"))
                    if future and not future.done():
                        if "error" in message: future.set_exception(RuntimeError(str(message["error"])))
                        else: future.set_result(message.get("result", {}))
                    continue
                method, params = message["method"], message.get("params", {})
                if "id" in message:
                    if method in APPROVAL_METHODS:
                        print("\n[Permission requested — review in OmaPill]", flush=True)
                        self.approvals[message["id"]] = asyncio.create_task(self.approve(message))
                    else:
                        # Never silently accept new request types or MCP elicitations.
                        await self.send({"id": message["id"], "error": {"code": -32601,
                            "message": "This terminal client does not support " + method}})
                    continue
                if method == "serverRequest/resolved":
                    task = self.approvals.pop(params.get("requestId"), None)
                    if task: task.cancel()
                elif method == "item/started":
                    item = params.get("item", {})
                    self.items[item.get("id")] = item
                    if item.get("type") == "commandExecution": print("\n$ " + str(item.get("command", "")), flush=True)
                elif method in ("item/agentMessage/delta", "item/commandExecution/outputDelta"):
                    print(params.get("delta", ""), end="", flush=True)
                elif method == "turn/started": self.turn = params.get("turn", {}).get("id")
                elif method == "turn/completed":
                    for task in self.approvals.values(): task.cancel()
                    self.approvals.clear()
                    turn = params.get("turn", {})
                    print("\n[" + str(turn.get("status", "completed")) + "]", flush=True)
                    if turn.get("error"): print(str(turn["error"]), file=sys.stderr)
                    self.finished.set()
                elif method == "error": print("\n" + str(params.get("error", params)), file=sys.stderr)
        finally:
            for task in self.approvals.values(): task.cancel()
            for future in self.requests.values():
                if not future.done(): future.set_exception(RuntimeError("Codex app-server disconnected"))
            self.finished.set()

    async def run(self):
        self.proc = await asyncio.create_subprocess_exec("codex", "app-server", cwd=self.cwd,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=None, limit=8 * 1024 * 1024)
        reader = asyncio.create_task(self.reader())
        try:
            await self.call("initialize", {"clientInfo": {"name": "omapill", "title": "OmaPill", "version": "0.1.0"}})
            await self.send({"method": "initialized", "params": {}})
            params = {"cwd": self.cwd, "approvalPolicy": "on-request", "sandbox": "workspace-write"}
            if self.resume: params["threadId"] = self.resume
            result = await self.call("thread/resume" if self.resume else "thread/start", params)
            self.thread = result["thread"]["id"]
            print("OmaPill Codex • " + self.thread + "\nType a prompt; /quit exits. Approvals appear in the pill.")
            while self.proc.returncode is None:
                try: prompt = await asyncio.to_thread(input, "\nYou › ")
                except EOFError: break
                if prompt.strip() == "/quit": break
                if not prompt.strip(): continue
                self.finished.clear()
                await self.call("turn/start", {"threadId": self.thread, "input": [{"type": "text", "text": prompt}]})
                await self.finished.wait()
                if reader.done(): break
        finally:
            for task in self.approvals.values(): task.cancel()
            if self.proc.returncode is None:
                self.proc.terminate()
                try: await asyncio.wait_for(self.proc.wait(), 5)
                except asyncio.TimeoutError: self.proc.kill(); await self.proc.wait()
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
