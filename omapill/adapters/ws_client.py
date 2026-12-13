from __future__ import annotations

import asyncio
import base64
import dataclasses
import hashlib
import json
import os
import re
import ssl
import struct
from typing import Any
from urllib.parse import parse_qsl, urlparse

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

OP_CONTINUATION = 0x0
OP_TEXT = 0x1
OP_BINARY = 0x2
OP_CLOSE = 0x8
OP_PING = 0x9
OP_PONG = 0xA

DEFAULT_MAX_FRAME_SIZE = 4 * 1024 * 1024  # 4 MiB
MAX_HEADER_LINES = 100
MAX_HEADER_BYTES = 16 * 1024
MAX_FRAGMENTS = 256
PONG_SENTINEL = object()


class WebSocketError(RuntimeError):
    """Raised on RFC 6455 protocol, handshake, or framing errors."""


@dataclasses.dataclass(frozen=True)
class WebSocketFrame:
    fin: bool
    opcode: int
    payload: bytes
    masked: bool = False


_WS_SECRET_PARAM_RE = re.compile(
    r"(token|password|passwd|pwd|secret|api[_-]?key|auth|bearer|credential|private[_-]?key|session|cookie|key)",
    re.IGNORECASE,
)


def validate_ws_url(url: str) -> tuple[str, str, int, str]:
    """Validate a ``ws://`` or ``wss://`` URL and return ``(scheme, host, port, target)``."""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("WebSocket URL is required")
    if any(ch in url for ch in ("\r", "\n", "\x00")):
        raise ValueError("WebSocket URL contains forbidden control characters")
    parsed = urlparse(url.strip())
    scheme = parsed.scheme.lower()
    if scheme not in ("ws", "wss"):
        raise ValueError("WebSocket URL must use ws:// or wss://")
    if not parsed.hostname:
        raise ValueError("WebSocket URL must include a hostname")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("WebSocket URL must not embed credentials")
    if parsed.fragment:
        raise ValueError("WebSocket URL must not include a fragment")
    if parsed.query:
        for k, _v in parse_qsl(parsed.query, keep_blank_values=True):
            if _WS_SECRET_PARAM_RE.search(k):
                raise ValueError("WebSocket URL must not embed query credentials")
    try:
        raw_port = parsed.port
    except ValueError as exc:
        raise ValueError("WebSocket port invalid") from exc
    port = raw_port if raw_port is not None else (443 if scheme == "wss" else 80)
    if not (1 <= port <= 65535):
        raise ValueError("WebSocket port out of range")
    target = parsed.path or "/"
    if parsed.query:
        target = f"{target}?{parsed.query}"
    return scheme, parsed.hostname, port, target


def compute_accept_key(sec_key: str) -> str:
    digest = hashlib.sha1((sec_key + WS_GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def _apply_mask(payload: bytes, mask_key: bytes) -> bytes:
    if len(mask_key) != 4:
        raise ValueError("RFC 6455 mask key must be exactly 4 bytes")
    if not payload:
        return b""
    return bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))


def encode_frame(
    opcode: int,
    payload: bytes = b"",
    *,
    fin: bool = True,
    mask: bool = True,
    mask_key: bytes | None = None,
) -> bytes:
    """Encode a single RFC 6455 WebSocket frame."""
    if not (0 <= opcode <= 0xF):
        raise ValueError("Invalid WebSocket opcode")
    if not isinstance(payload, (bytes, bytearray, memoryview)):
        raise TypeError("WebSocket payload must be bytes-like")
    raw = bytes(payload)
    length = len(raw)
    first_byte = (0x80 if fin else 0x00) | (opcode & 0x0F)
    mask_bit = 0x80 if mask else 0x00

    header = bytearray([first_byte])
    if length < 126:
        header.append(mask_bit | length)
    elif length <= 0xFFFF:
        header.append(mask_bit | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(mask_bit | 127)
        header.extend(struct.pack("!Q", length))

    if mask:
        key = mask_key if mask_key is not None else os.urandom(4)
        if len(key) != 4:
            raise ValueError("mask_key must be 4 bytes")
        header.extend(key)
        return bytes(header) + _apply_mask(raw, key)
    return bytes(header) + raw


def decode_frame(
    data: bytes,
    *,
    max_size: int = DEFAULT_MAX_FRAME_SIZE,
) -> tuple[WebSocketFrame, bytes]:
    """Decode one RFC 6455 frame from a byte buffer; returns ``(frame, remaining)``."""
    if len(data) < 2:
        raise ValueError("Incomplete WebSocket frame header")
    b0, b1 = data[0], data[1]
    if b0 & 0x70:
        raise WebSocketError("Non-zero RSV bits in WebSocket frame")
    fin = bool(b0 & 0x80)
    opcode = b0 & 0x0F
    masked = bool(b1 & 0x80)
    length = b1 & 0x7F
    if opcode >= 0x8:
        if not fin:
            raise WebSocketError("Fragmented WebSocket control frame")
        if length > 125:
            raise WebSocketError("WebSocket control frame payload exceeds 125 bytes")
        if opcode == OP_CLOSE and length == 1:
            raise WebSocketError("Invalid 1-byte WebSocket close payload")
    offset = 2

    if length == 126:
        if len(data) < offset + 2:
            raise ValueError("Incomplete 16-bit WebSocket length")
        length = struct.unpack("!H", data[offset:offset + 2])[0]
        offset += 2
    elif length == 127:
        if len(data) < offset + 8:
            raise ValueError("Incomplete 64-bit WebSocket length")
        length = struct.unpack("!Q", data[offset:offset + 8])[0]
        offset += 8

    if length > max_size:
        raise WebSocketError(f"WebSocket frame exceeds maximum size ({length} > {max_size})")

    mask_key = b""
    if masked:
        if len(data) < offset + 4:
            raise ValueError("Incomplete WebSocket mask key")
        mask_key = data[offset:offset + 4]
        offset += 4

    if len(data) < offset + length:
        raise ValueError("Incomplete WebSocket payload")

    payload = data[offset:offset + length]
    if masked:
        payload = _apply_mask(payload, mask_key)
    return WebSocketFrame(fin=fin, opcode=opcode, payload=payload, masked=masked), data[offset + length:]


async def read_frame(
    reader: asyncio.StreamReader,
    *,
    max_size: int = DEFAULT_MAX_FRAME_SIZE,
    require_unmasked: bool = False,
) -> WebSocketFrame:
    """Read and decode one RFC 6455 frame from an asyncio StreamReader."""
    head = await reader.readexactly(2)
    b0, b1 = head[0], head[1]
    if b0 & 0x70:
        raise WebSocketError("Non-zero RSV bits in WebSocket frame")
    fin = bool(b0 & 0x80)
    opcode = b0 & 0x0F
    masked = bool(b1 & 0x80)
    if require_unmasked and masked:
        raise WebSocketError("Server sent masked WebSocket frame")
    length = b1 & 0x7F
    if opcode >= 0x8:
        if not fin:
            raise WebSocketError("Fragmented WebSocket control frame")
        if length > 125:
            raise WebSocketError("WebSocket control frame payload exceeds 125 bytes")
        if opcode == OP_CLOSE and length == 1:
            raise WebSocketError("Invalid 1-byte WebSocket close payload")

    if length == 126:
        length = struct.unpack("!H", await reader.readexactly(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", await reader.readexactly(8))[0]

    if length > max_size:
        raise WebSocketError(f"WebSocket frame exceeds maximum size ({length} > {max_size})")

    mask_key = await reader.readexactly(4) if masked else b""
    payload = await reader.readexactly(length) if length else b""
    if masked:
        payload = _apply_mask(payload, mask_key)
    return WebSocketFrame(fin=fin, opcode=opcode, payload=payload, masked=masked)


class AsyncWebSocketClient:
    """Lightweight stdlib-only asyncio RFC 6455 WebSocket client (ws:// and wss://)."""

    def __init__(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: float = 10.0,
        max_frame_size: int = DEFAULT_MAX_FRAME_SIZE,
        max_fragments: int = MAX_FRAGMENTS,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        self.scheme, self.host, self.port, self.target = validate_ws_url(url)
        self.url = url.strip()
        self.headers = dict(headers or {})
        self.timeout = float(timeout)
        self.max_frame_size = int(max_frame_size)
        self.max_fragments = max(1, int(max_fragments))
        self.ssl_context = ssl_context
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._closed: bool = True
        self._close_code: int | None = None

    @staticmethod
    def _remaining(deadline: float) -> float:
        rem = deadline - asyncio.get_running_loop().time()
        if rem <= 0.0:
            raise asyncio.TimeoutError("WebSocket deadline exceeded")
        return rem

    @property
    def closed(self) -> bool:
        return self._closed or self._writer is None

    async def __aenter__(self) -> AsyncWebSocketClient:
        await self.connect()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()

    async def connect(self) -> None:
        ssl_ctx = None
        server_hostname = None
        if self.scheme == "wss":
            ssl_ctx = self.ssl_context or ssl.create_default_context()
            server_hostname = self.host

        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(
                self.host,
                self.port,
                ssl=ssl_ctx,
                server_hostname=server_hostname,
                limit=self.max_frame_size,
            ),
            timeout=self.timeout,
        )
        self._reader = reader
        self._writer = writer
        self._closed = False
        try:
            await self._handshake()
        except Exception:
            await self._force_close()
            raise

    async def _handshake(self) -> None:
        assert self._reader is not None and self._writer is not None
        deadline = asyncio.get_running_loop().time() + self.timeout
        sec_key = base64.b64encode(os.urandom(16)).decode("ascii")
        default_port = 443 if self.scheme == "wss" else 80
        host_header = f"{self.host}:{self.port}" if self.port != default_port else self.host
        if ":" in self.host and not self.host.startswith("["):
            host_header = f"[{self.host}]:{self.port}" if self.port != default_port else f"[{self.host}]"

        lines = [
            f"GET {self.target} HTTP/1.1",
            f"Host: {host_header}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {sec_key}",
            "Sec-WebSocket-Version: 13",
        ]
        for key, value in self.headers.items():
            if any(ch in str(key) + str(value) for ch in ("\r", "\n", "\x00")):
                raise ValueError("Invalid WebSocket header value")
            lines.append(f"{key}: {value}")
        lines.extend(["", ""])
        self._writer.write("\r\n".join(lines).encode("ascii"))
        await asyncio.wait_for(self._writer.drain(), timeout=self._remaining(deadline))

        status_line = await asyncio.wait_for(self._reader.readline(), timeout=self._remaining(deadline))
        if not status_line:
            raise WebSocketError("Connection closed during WebSocket handshake")
        if len(status_line) > MAX_HEADER_BYTES:
            raise WebSocketError("WebSocket handshake status line too large")
        status_text = status_line.decode("latin1", errors="replace").strip()
        parts = status_text.split(" ", 2)
        if len(parts) < 2 or parts[1] != "101":
            raise WebSocketError(f"WebSocket upgrade rejected ({parts[1] if len(parts) > 1 else status_text})")

        resp_headers: dict[str, str] = {}
        total_bytes = len(status_line)
        terminated = False
        for _ in range(MAX_HEADER_LINES):
            raw_line = await asyncio.wait_for(self._reader.readline(), timeout=self._remaining(deadline))
            total_bytes += len(raw_line)
            if total_bytes > MAX_HEADER_BYTES:
                raise WebSocketError("WebSocket handshake headers exceed size limit")
            if raw_line in (b"\r\n", b"\n", b""):
                terminated = raw_line in (b"\r\n", b"\n")
                break
            decoded = raw_line.decode("latin1", errors="replace").strip()
            if ":" in decoded:
                k, v = decoded.split(":", 1)
                key_l = k.strip().lower()
                if key_l in resp_headers:
                    resp_headers[key_l] = resp_headers[key_l] + ", " + v.strip()
                else:
                    resp_headers[key_l] = v.strip()
        if not terminated:
            raise WebSocketError("WebSocket handshake headers exceeded maximum line count or closed early")

        if resp_headers.get("upgrade", "").strip().lower() != "websocket":
            raise WebSocketError("Missing or invalid Upgrade: websocket header")
        conn_tokens = {tok.strip().lower() for tok in resp_headers.get("connection", "").split(",") if tok.strip()}
        if "upgrade" not in conn_tokens:
            raise WebSocketError("Missing or invalid Connection: Upgrade header")

        expected_accept = compute_accept_key(sec_key)
        if resp_headers.get("sec-websocket-accept") != expected_accept:
            raise WebSocketError("Invalid Sec-WebSocket-Accept response header")

    async def _send_raw(self, opcode: int, payload: bytes, *, timeout: float | None = None) -> None:
        if self.closed or self._writer is None:
            raise WebSocketError("WebSocket is closed")
        self._writer.write(encode_frame(opcode, payload, fin=True, mask=True))
        await asyncio.wait_for(self._writer.drain(), timeout=self.timeout if timeout is None else timeout)

    async def send_text(self, text: str) -> None:
        await self._send_raw(OP_TEXT, text.encode("utf-8"))

    async def send_json(self, obj: Any) -> None:
        await self.send_text(json.dumps(obj, separators=(",", ":")))

    async def send_bytes(self, data: bytes) -> None:
        await self._send_raw(OP_BINARY, data)

    async def send_ping(self, payload: bytes = b"", *, timeout: float | None = None) -> None:
        await self._send_raw(OP_PING, payload[:125], timeout=timeout)

    async def send_pong(self, payload: bytes = b"", *, timeout: float | None = None) -> None:
        await self._send_raw(OP_PONG, payload[:125], timeout=timeout)

    async def recv(self, timeout: float | None = None, *, return_on_pong: bool = False) -> Any:
        """Receive the next complete text/binary message, handling ping/pong/close."""
        if self.closed or self._reader is None:
            return None

        deadline = (asyncio.get_running_loop().time() + float(timeout)) if timeout is not None else None
        fragments: list[bytes] = []
        message_opcode: int | None = None
        total_len = 0

        while True:
            coro = read_frame(self._reader, max_size=self.max_frame_size, require_unmasked=True)
            try:
                if deadline is not None:
                    frame = await asyncio.wait_for(coro, timeout=self._remaining(deadline))
                else:
                    frame = await coro
            except (asyncio.IncompleteReadError, ConnectionError):
                await self._force_close()
                return None
            except WebSocketError:
                await self._force_close()
                raise

            if frame.masked:
                await self._force_close()
                raise WebSocketError("Server sent masked WebSocket frame")

            if frame.opcode == OP_PING:
                pong_timeout = self._remaining(deadline) if deadline is not None else self.timeout
                await self.send_pong(frame.payload[:125], timeout=pong_timeout)
                continue
            if frame.opcode == OP_PONG:
                if return_on_pong and message_opcode is None:
                    return PONG_SENTINEL
                continue
            if frame.opcode == OP_CLOSE:
                if len(frame.payload) == 1:
                    await self._force_close()
                    raise WebSocketError("Invalid 1-byte WebSocket close payload")
                if len(frame.payload) >= 2:
                    self._close_code = struct.unpack("!H", frame.payload[:2])[0]
                if not self._closed:
                    try:
                        close_timeout = self._remaining(deadline) if deadline is not None else self.timeout
                        await self._send_raw(OP_CLOSE, frame.payload[:2], timeout=close_timeout)
                    except asyncio.TimeoutError:
                        await self._force_close()
                        raise
                    except Exception:
                        pass
                await self._force_close()
                return None

            if frame.opcode in (OP_TEXT, OP_BINARY):
                if message_opcode is not None:
                    raise WebSocketError("Unexpected new data frame inside fragmented message")
                message_opcode = frame.opcode
                fragments = [frame.payload]
                total_len = len(frame.payload)
            elif frame.opcode == OP_CONTINUATION:
                if message_opcode is None:
                    raise WebSocketError("Unexpected continuation frame")
                if len(fragments) >= self.max_fragments:
                    raise WebSocketError(f"Fragmented WebSocket message exceeds maximum fragment count ({self.max_fragments})")
                total_len += len(frame.payload)
                if total_len > self.max_frame_size:
                    raise WebSocketError("Fragmented WebSocket message exceeds maximum size")
                fragments.append(frame.payload)
            else:
                raise WebSocketError(f"Unsupported WebSocket opcode: {frame.opcode}")

            if frame.fin:
                payload = b"".join(fragments)
                if message_opcode == OP_TEXT:
                    return payload.decode("utf-8", errors="replace")
                return payload

    async def recv_json(self, timeout: float | None = None, *, return_on_pong: bool = False) -> Any:
        message = await self.recv(timeout=timeout, return_on_pong=return_on_pong)
        if message is None or message is PONG_SENTINEL:
            return message
        if isinstance(message, bytes):
            message = message.decode("utf-8", errors="replace")
        return json.loads(message)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        if not self._closed and self._writer is not None:
            payload = struct.pack("!H", code) + reason.encode("utf-8")[:123]
            try:
                await self._send_raw(OP_CLOSE, payload)
            except Exception:
                pass
        await self._force_close()

    async def _force_close(self) -> None:
        self._closed = True
        writer = self._writer
        self._writer = None
        self._reader = None
        if writer is not None:
            try:
                writer.close()
                await asyncio.wait_for(writer.wait_closed(), timeout=2.0)
            except Exception:
                pass
