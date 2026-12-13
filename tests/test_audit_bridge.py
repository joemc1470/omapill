import asyncio
import json
import threading
import unittest
import urllib.error
from unittest.mock import AsyncMock, MagicMock, patch

from omapill.bridge import Bridge
from omapill.codex import CodexSession
from omapill import plexamp


TOKEN = "t" * 20
SERVER = {"machineIdentifier": "trusted", "protocol": "https", "address": "trusted.plex.direct", "port": "32400"}
RESOURCES = b'''<MediaContainer><Device clientIdentifier="trusted" provides="server">
<Connection protocol="https" address="trusted.plex.direct" port="32400" uri="https://trusted.plex.direct:32400"/>
<Connection protocol="http" address="192.168.1.50" port="32400" uri="http://192.168.1.50:32400"/>
</Device></MediaContainer>'''


def response(body):
    result = MagicMock()
    result.__enter__.return_value.read.return_value = body
    return result


def memory_bridge():
    store = MagicMock()
    store.files.return_value = []
    store.clipboard.return_value = []
    store.clipboard_error = ""
    # The Plexamp integration is opt-in; these tests exercise it switched on.
    with patch("omapill.bridge.config", return_value={"plexamp": True}), patch("omapill.bridge.Downloads"):
        return Bridge(store, emit=MagicMock())


async def socket_message(bridge, op, data=None):
    reader = asyncio.StreamReader()
    reader.feed_data(json.dumps({"op": op, "data": data or {}}).encode() + b"\n")
    writer = MagicMock(drain=AsyncMock(), wait_closed=AsyncMock())
    await bridge.handle(reader, writer)
    return json.loads(writer.write.call_args.args[0])


class ApprovalChannelTests(unittest.IsolatedAsyncioTestCase):
    async def test_ui_can_resolve_before_approval_waiter_starts_once(self):
        bridge = memory_bridge()
        identity = bridge.approvals.create({"provider": "Codex", "session": "fixture-thread"})
        waiter = asyncio.create_task(bridge.approvals.wait(identity))
        record = bridge.approvals.records()[0]
        data = {"id": identity, "fingerprint": record["fingerprint"], "decision": "allow"}
        try:
            # No yield before resolving: the provider waiter has not run yet.
            await bridge.dispatch("approval.resolve", data)
            self.assertEqual(bridge.approvals.records(), [])
            with self.assertRaises(ValueError):
                await bridge.dispatch("approval.resolve", data)
            self.assertEqual(await waiter, "allow")
        finally:
            bridge.approvals.close()
            await asyncio.gather(waiter, return_exceptions=True)

    async def test_socket_cannot_resolve_provider_approval_but_ui_can_once(self):
        bridge = memory_bridge()
        session = CodexSession("/tmp")
        session.thread = "fixture-thread"
        session.proc = MagicMock(returncode=None)
        session.send = AsyncMock()
        session.approvals["request-42"] = True

        async def provider_rpc(op, data, **kwargs):
            reply = await socket_message(bridge, op, data)
            if not reply["ok"]:
                raise RuntimeError(reply["error"])
            return reply["result"]

        with patch("omapill.codex.rpc", side_effect=provider_rpc):
            task = asyncio.create_task(session.approve({"id": "request-42", "method": "item/commandExecution/requestApproval", "params": {}}))
            try:
                for _ in range(20):
                    if bridge.approvals.records():
                        break
                    await asyncio.sleep(0)
                status = await socket_message(bridge, "status")
                self.assertEqual(status["result"]["pendingApprovalsCount"], 1)
                sock_record = status["result"]["approvals"][0]
                self.assertNotIn("fingerprint", sock_record)
                self.assertNotIn("details", sock_record)
                record = bridge.approvals.records()[0]
                data = {"id": record["id"], "fingerprint": record["fingerprint"], "decision": "allow"}
                reply = await socket_message(bridge, "approval.resolve", data)
                self.assertFalse(reply["ok"])
                self.assertIn("UI", reply["error"])
                session.send.assert_not_awaited()
                # dispatch is the trusted stdin UI path, unlike handle's socket path.
                await bridge.dispatch("approval.resolve", data)
                await task
                session.send.assert_awaited_once_with({"id": "request-42", "result": {"decision": "accept"}})
                with self.assertRaises(ValueError):
                    await bridge.dispatch("approval.resolve", data)
            finally:
                bridge.approvals.close()
                await task


class PlexTrustTests(unittest.IsolatedAsyncioTestCase):
    async def test_play_discovery_and_playback_leave_event_loop_responsive(self):
        for kind, key in (("playlist", "42"), ("station", "/library/sections/3/stations/1")):
            with self.subTest(kind=kind):
                bridge = memory_bridge()
                bridge.plex_server = SERVER
                bridge.state["plexamp"] = {"playlists": [{"kind": kind, "key": key}]}
                progress = threading.Event()
                loop_thread = threading.get_ident()

                def discover(request, timeout=6):
                    self.assertNotEqual(threading.get_ident(), loop_thread)
                    self.assertTrue(progress.wait(1), "event loop stalled during discovery")
                    return response(RESOURCES)

                def play(*args):
                    self.assertNotEqual(threading.get_ident(), loop_thread)

                asyncio.get_running_loop().call_soon(progress.set)
                with patch("omapill.plexamp.find_token", return_value=TOKEN), \
                     patch("omapill.plexamp._open", side_effect=discover) as transport, \
                     patch("omapill.plexamp.Plex.play", side_effect=play) as playback, \
                     patch.object(bridge, "plexamp_refresh", AsyncMock()) as refresh:
                    try:
                        await bridge.dispatch("plexamp.play", {"kind": kind, "key": key})
                        await asyncio.gather(*bridge.tasks)
                        transport.assert_called_once()
                        playback.assert_called_once_with(kind, key)
                        refresh.assert_awaited_once_with(force=True)
                    finally:
                        bridge.approvals.close()

    async def refresh_with(self, server):
        bridge = memory_bridge()
        calls = []

        def open_request(request, timeout=6):
            calls.append(request)
            if request.full_url.startswith("https://plex.tv/api/resources?"):
                return response(RESOURCES)
            return response(b'{"MediaContainer":{"Metadata":[{"userRating":10}]}}')

        tl = {"server": server, "track": {"ratingKey": "123"}, "state": "playing", "shuffle": False, "repeat": 0}
        with patch("omapill.plexamp.timeline", return_value=tl), patch("omapill.plexamp.find_token", return_value=TOKEN), \
             patch("omapill.plexamp._open", side_effect=open_request):
            await bridge.plexamp_refresh()
        return bridge, calls

    async def test_forged_timeline_cannot_send_token_to_attacker(self):
        for server in (dict(SERVER, address="attacker.example"), dict(SERVER, machineIdentifier="unknown")):
            bridge, calls = await self.refresh_with(server)
            self.assertFalse(any("attacker.example" in r.full_url for r in calls))
            self.assertFalse(any("/library/metadata/" in r.full_url for r in calls))
            self.assertTrue(bridge.state["plexamp"].get("error"))

    async def test_authorized_https_server_still_gets_metadata(self):
        bridge, calls = await self.refresh_with(SERVER)
        self.assertEqual(calls[0].full_url, "https://plex.tv/api/resources?includeHttps=1")
        self.assertTrue(any(r.full_url == "https://trusted.plex.direct:32400/library/metadata/123" and
                            r.get_header("X-plex-token") == TOKEN for r in calls))
        self.assertTrue(bridge.state["plexamp"]["liked"])

    async def test_authorized_http_timeline_uses_secure_resource_connection(self):
        bridge, calls = await self.refresh_with(dict(SERVER, protocol="http", address="192.168.1.50"))
        self.assertFalse(any(r.full_url.startswith("http:") and r.get_header("X-plex-token") for r in calls))
        self.assertTrue(any(r.full_url.startswith("https://trusted.plex.direct:") for r in calls))
        self.assertTrue(bridge.state["plexamp"]["liked"])


class DesktopPollTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_sink_does_not_stall_remaining_refresh(self):
        bridge = memory_bridge()
        volumes = [{"percent": 40, "muted": False}, None, {"percent": 60, "muted": False}]
        states = [{"volume": v, "brightness": 50, "battery": None} for v in volumes]
        bridge.download_tracker.scan.return_value = ([], [])
        snapshots = []

        async def step(_):
            snapshots.append(dict(bridge.state["system"]))
            if len(snapshots) == 3:
                raise asyncio.CancelledError()

        folder = MagicMock()
        folder.is_dir.return_value = False
        with patch("omapill.bridge.system_status", AsyncMock(side_effect=states)), \
             patch("omapill.bridge.usage_records", return_value=[{"fresh": True}]) as usage, \
             patch("omapill.bridge.pods_status", return_value=None), \
             patch("omapill.bridge.agent_windows", AsyncMock(return_value=[{"id": "fresh-window"}])) as windows, \
             patch("omapill.bridge.screenshot_dir", return_value=folder), patch("omapill.bridge.asyncio.sleep", side_effect=step):
            with self.assertRaises(asyncio.CancelledError):
                await bridge.poll()
        self.assertEqual([s["volume"] for s in snapshots], volumes)
        self.assertEqual(usage.call_count, 3)
        self.assertEqual(windows.await_count, 3)
        self.assertEqual(bridge.download_tracker.scan.call_count, 3)
        self.assertEqual(bridge.state["agentWindows"], [{"id": "fresh-window"}])
        self.assertFalse(any(call.args[0].get("type") == "error" for call in bridge.emit.call_args_list))


class PlexRatingTests(unittest.IsolatedAsyncioTestCase):
    async def test_rating_rejects_stale_or_missing_track_and_server_identity(self):
        bridge = memory_bridge()
        bridge.state["plexamp"] = {"available": True, "serverId": "trusted", "track": {"ratingKey": "A"}, "liked": False}
        fake_plex = MagicMock()
        with patch.object(bridge, "plex", return_value=fake_plex), \
             patch("omapill.plexamp.timeline", return_value={"server": SERVER, "track": {"ratingKey": "B"}}):
            for data in ({"liked": True}, {"liked": True, "ratingKey": "B", "serverId": "trusted"},
                         {"liked": True, "ratingKey": "A", "serverId": "other"},
                         {"liked": True, "ratingKey": "A", "serverId": "trusted"}):
                with self.assertRaises(ValueError):
                    await bridge.dispatch("plexamp.like", data)
            fake_plex.rate.assert_not_called()
        self.assertFalse(bridge.state["plexamp"]["liked"])

    async def test_rating_accepts_same_track_only_on_same_server(self):
        bridge = memory_bridge()
        bridge.state["plexamp"] = {"available": True, "serverId": "trusted", "track": {"ratingKey": "A"}, "liked": False}
        fake_plex = MagicMock()
        data = {"liked": True, "ratingKey": "A", "serverId": "trusted"}
        with patch.object(bridge, "plex", return_value=fake_plex), \
             patch("omapill.plexamp.timeline", return_value={"server": dict(SERVER, machineIdentifier="other"), "track": {"ratingKey": "A"}}):
            with self.assertRaises(ValueError):
                await bridge.dispatch("plexamp.like", data)
            fake_plex.rate.assert_not_called()
        with patch.object(bridge, "plex", return_value=fake_plex), \
             patch("omapill.plexamp.timeline", return_value={"server": SERVER, "track": {"ratingKey": "A"}}):
            await bridge.dispatch("plexamp.like", data)
            fake_plex.rate.assert_called_once_with("A", True)
        self.assertTrue(bridge.state["plexamp"]["liked"])


class PlexTokenRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_401_rediscovers_newest_live_account_write(self):
        from test_plex_tokens import OLD, NEW, ACCOUNT, account, batch, record
        bridge = memory_bridge()
        content = record(batch(10, [(ACCOUNT, account(OLD))]))
        tokens = []

        def open_request(request, timeout=6):
            nonlocal content
            tokens.append(request.get_header("X-plex-token"))
            if len(tokens) == 1:
                content += record(batch(20, [(ACCOUNT, account(NEW))]))
                raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, None)
            if request.full_url.startswith("https://plex.tv/"):
                return response(RESOURCES)
            return response(b'{"MediaContainer":{"Metadata":[{"userRating":10}]}}')

        tl = {"server": SERVER, "track": {"ratingKey": "123"}, "state": "playing", "shuffle": False, "repeat": 0}
        with patch("omapill.plexamp.timeline", return_value=tl), patch("omapill.plexamp._open", side_effect=open_request), \
             patch("omapill.plexamp.glob.glob", side_effect=lambda pattern: ["/fixture/000001.log"] if pattern.endswith(".log") else []), \
             patch("omapill.plexamp.Path.read_bytes", return_value=None) as read:
            read.side_effect = lambda: content
            await bridge.plexamp_refresh()
            self.assertEqual(bridge.plex_token, "")
            await bridge.plexamp_refresh()
        self.assertEqual(tokens[0], OLD)
        self.assertTrue(all(token == NEW for token in tokens[1:]))
        self.assertEqual(bridge.plex_token, NEW)
        self.assertTrue(bridge.state["plexamp"]["liked"])
