"""
AZARK OS — SENTINEL-NX Egress Proxy Server.
High-performance, fail-closed asyncio forward proxy enforcing domain/IP allowlists,
DNS resolution safety, and structured security auditing.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
from typing import Callable, List, Optional
from urllib.parse import urlparse

from core.security.egress.models import (
    EgressAction,
    EgressAuditEvent,
    EgressPolicy,
    EgressProtocol,
)

logger = logging.getLogger("AZARK.Security.SentinelProxy")


class SentinelEgressProxy:
    """
    Lightweight forward proxy mediating outbound sandbox traffic.
    Inspects HTTP requests and CONNECT tunnels against an active EgressPolicy.
    """

    def __init__(
        self,
        policy: EgressPolicy,
        host: str = "127.0.0.1",
        port: int = 18080,
        audit_callback: Optional[Callable[[EgressAuditEvent], None]] = None,
    ):
        self.policy = policy
        self.host = host
        self.port = port
        self.audit_callback = audit_callback
        self.server: Optional[asyncio.Server] = None
        self.audit_logs: List[EgressAuditEvent] = []
        self._is_running = False

    async def start(self) -> None:
        """Starts the proxy server loop."""
        self.server = await asyncio.start_server(
            self._handle_client,
            self.host,
            self.port,
        )
        if self.server and self.server.sockets:
            self.port = self.server.sockets[0].getsockname()[1]
        self._is_running = True
        logger.info(f"Sentinel Egress Proxy listening on {self.host}:{self.port}")

    async def stop(self) -> None:
        """Stops the proxy server."""
        self._is_running = False
        if self.server:
            self.server.close()
            await self.server.wait_closed()
            logger.info("Sentinel Egress Proxy stopped.")

    def _record_audit(
        self,
        action: EgressAction,
        target_host: str,
        target_port: int,
        protocol: EgressProtocol,
        reason: Optional[str] = None,
        client_ip: Optional[str] = None,
    ) -> None:
        event = EgressAuditEvent(
            session_id=self.policy.session_id,
            task_id=self.policy.task_id,
            action=action,
            target_host=target_host,
            target_port=target_port,
            protocol=protocol,
            reason=reason,
            client_ip=client_ip,
        )
        self.audit_logs.append(event)
        if self.audit_callback:
            try:
                self.audit_callback(event)
            except Exception as e:
                logger.error(f"Error in audit callback: {e}")

    async def _resolve_and_validate_ip(self, host: str) -> tuple[bool, Optional[str]]:
        """Resolves hostname and verifies that resolved IP addresses do not violate security gates."""
        loop = asyncio.get_running_loop()
        try:
            addr_info = await loop.getaddrinfo(host, None, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM)
        except socket.gaierror as e:
            return False, f"DNS resolution failed: {e}"

        for family, _, _, _, sockaddr in addr_info:
            ip_str = sockaddr[0]
            try:
                ip_obj = ipaddress.ip_address(ip_str)
                if self.policy.block_private_networks and (
                    ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved
                ):
                    return False, f"Resolved IP {ip_str} belongs to private/internal network."
                if self.policy.block_cloud_metadata and ip_str == "169.254.169.254":
                    return False, "Resolved IP matches cloud metadata service."
            except ValueError:
                return False, f"Invalid resolved IP format: {ip_str}"

        return True, None

    async def _handle_client(
        self,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
    ) -> None:
        peer = client_writer.get_extra_info("peername")
        client_ip = peer[0] if peer else "unknown"

        try:
            header_data = await client_reader.readuntil(b"\r\n\r\n")
        except Exception:
            client_writer.close()
            await client_writer.wait_closed()
            return

        lines = header_data.decode("latin1", errors="replace").split("\r\n")
        if not lines or not lines[0]:
            client_writer.close()
            await client_writer.wait_closed()
            return

        request_line = lines[0].split()
        if len(request_line) < 3:
            client_writer.close()
            await client_writer.wait_closed()
            return

        method, target, version = request_line[0], request_line[1], request_line[2]

        if method.upper() == "CONNECT":
            await self._handle_connect(target, client_reader, client_writer, client_ip)
        else:
            await self._handle_http(method, target, version, lines[1:], header_data, client_reader, client_writer, client_ip)

    async def _handle_connect(
        self,
        target: str,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
        client_ip: str,
    ) -> None:
        """Handles HTTP CONNECT tunneling for TLS/HTTPS traffic."""
        try:
            if ":" in target:
                host, port_str = target.split(":", 1)
                port = int(port_str)
            else:
                host = target
                port = 443
        except ValueError:
            client_writer.write(b"HTTP/1.1 400 Bad Request\r\n\r\n")
            await client_writer.drain()
            client_writer.close()
            return

        # 1. Evaluate against policy allowlist
        if not self.policy.is_destination_allowed(host, port):
            self._record_audit(EgressAction.DENY, host, port, EgressProtocol.HTTPS, "Policy allowlist violation", client_ip)
            client_writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Type: text/plain\r\n\r\nAZARK Egress Policy: Destination Forbidden\n")
            await client_writer.drain()
            client_writer.close()
            await client_writer.wait_closed()
            return

        # 2. DNS Resolution and IP boundary check (Anti-Rebinding & SSRF)
        valid_ip, reason = await self._resolve_and_validate_ip(host)
        if not valid_ip:
            self._record_audit(EgressAction.DENY, host, port, EgressProtocol.HTTPS, reason, client_ip)
            client_writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Type: text/plain\r\n\r\nAZARK Egress Policy: DNS/IP Boundary Blocked\n")
            await client_writer.drain()
            client_writer.close()
            await client_writer.wait_closed()
            return

        # 3. Establish tunnel to legitimate upstream
        try:
            remote_reader, remote_writer = await asyncio.open_connection(host, port)
        except Exception as e:
            client_writer.write(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            await client_writer.drain()
            client_writer.close()
            await client_writer.wait_closed()
            return

        client_writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        await client_writer.drain()

        self._record_audit(EgressAction.ALLOW, host, port, EgressProtocol.HTTPS, "Tunnel established", client_ip)

        # 4. Bidirectional raw stream forwarding
        async def forward(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
            try:
                while True:
                    data = await reader.read(16384)
                    if not data:
                        break
                    writer.write(data)
                    await writer.drain()
            except Exception:
                pass
            finally:
                writer.close()

        await asyncio.gather(
            forward(client_reader, remote_writer),
            forward(remote_reader, client_writer),
            return_exceptions=True,
        )

    async def _handle_http(
        self,
        method: str,
        target: str,
        version: str,
        headers: list[str],
        raw_header_bytes: bytes,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
        client_ip: str,
    ) -> None:
        """Handles plain HTTP requests."""
        parsed = urlparse(target)
        host = parsed.hostname
        port = parsed.port or 80

        if not host:
            for h in headers:
                if h.lower().startswith("host:"):
                    host_val = h.split(":", 1)[1].strip()
                    if ":" in host_val:
                        host, port_str = host_val.split(":", 1)
                        port = int(port_str)
                    else:
                        host = host_val
                    break

        if not host:
            client_writer.write(b"HTTP/1.1 400 Bad Request\r\n\r\n")
            await client_writer.drain()
            client_writer.close()
            return

        # 1. Policy check
        if not self.policy.is_destination_allowed(host, port):
            self._record_audit(EgressAction.DENY, host, port, EgressProtocol.HTTP, "Policy allowlist violation", client_ip)
            client_writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Type: text/plain\r\n\r\nAZARK Egress Policy: Destination Forbidden\n")
            await client_writer.drain()
            client_writer.close()
            await client_writer.wait_closed()
            return

        # 2. DNS/IP boundary check
        valid_ip, reason = await self._resolve_and_validate_ip(host)
        if not valid_ip:
            self._record_audit(EgressAction.DENY, host, port, EgressProtocol.HTTP, reason, client_ip)
            client_writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Type: text/plain\r\n\r\nAZARK Egress Policy: DNS/IP Boundary Blocked\n")
            await client_writer.drain()
            client_writer.close()
            await client_writer.wait_closed()
            return

        # 3. Forward request to upstream
        try:
            remote_reader, remote_writer = await asyncio.open_connection(host, port)
            remote_writer.write(raw_header_bytes)
            await remote_writer.drain()

            self._record_audit(EgressAction.ALLOW, host, port, EgressProtocol.HTTP, "Request forwarded", client_ip)

            while True:
                data = await remote_reader.read(16384)
                if not data:
                    break
                client_writer.write(data)
                await client_writer.drain()
        except Exception:
            client_writer.write(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            await client_writer.drain()
        finally:
            client_writer.close()
            await client_writer.wait_closed()
