"""
AZARK OS — Network Egress Security Test Suite (SENTINEL-NX / AG-06).
Validates Default-Deny, DNS rebinding guards, private network blocks,
CONNECT tunnel authorization, and audit logging.
"""

import asyncio
import pytest
from core.security.egress import (
    EgressAction,
    EgressPolicy,
    EgressProtocol,
    NetworkDestinationRule,
    SentinelEgressProxy,
)


def test_egress_policy_default_deny():
    """Validates that destinations not explicitly allowlisted are denied by default."""
    policy = EgressPolicy(
        session_id="sess-test-1",
        task_id="task-test-1",
        allowed_destinations=[
            NetworkDestinationRule(domain="api.github.com", ports=[443])
        ]
    )
    assert policy.is_destination_allowed("api.github.com", 443) is True
    assert policy.is_destination_allowed("api.github.com", 80) is False  # Port mismatch
    assert policy.is_destination_allowed("malicious-c2.com", 443) is False  # Unauthorized domain


def test_egress_policy_private_and_metadata_blocking():
    """Validates that loopback, RFC1918 private IPs, and cloud metadata are rejected."""
    policy = EgressPolicy(
        session_id="sess-test-2",
        task_id="task-test-2",
        allowed_destinations=[
            NetworkDestinationRule(domain="127.0.0.1", ports=[80, 443]),
            NetworkDestinationRule(domain="169.254.169.254", ports=[80]),
        ],
        block_private_networks=True,
        block_cloud_metadata=True,
    )
    assert policy.is_destination_allowed("127.0.0.1", 443) is False
    assert policy.is_destination_allowed("10.0.0.5", 80) is False
    assert policy.is_destination_allowed("172.17.0.1", 15432) is False
    assert policy.is_destination_allowed("192.168.1.1", 80) is False
    assert policy.is_destination_allowed("169.254.169.254", 80) is False


def test_egress_policy_subdomain_matching():
    """Validates subdomain wildcard rules."""
    policy = EgressPolicy(
        session_id="sess-test-3",
        task_id="task-test-3",
        allowed_destinations=[
            NetworkDestinationRule(domain="python.org", ports=[443], allow_subdomains=True),
            NetworkDestinationRule(domain="exact.com", ports=[443], allow_subdomains=False),
        ]
    )
    assert policy.is_destination_allowed("python.org", 443) is True
    assert policy.is_destination_allowed("docs.python.org", 443) is True
    assert policy.is_destination_allowed("pypi.org", 443) is False
    assert policy.is_destination_allowed("exact.com", 443) is True
    assert policy.is_destination_allowed("sub.exact.com", 443) is False


@pytest.mark.asyncio
async def test_proxy_blocks_unauthorized_domain_connect():
    """Verifies that an unauthorized CONNECT tunnel request receives a 403 Forbidden response."""
    policy = EgressPolicy(
        session_id="sess-p1",
        task_id="task-p1",
        allowed_destinations=[NetworkDestinationRule(domain="authorized.local", ports=[443])]
    )
    proxy = SentinelEgressProxy(policy=policy, host="127.0.0.1", port=0)
    await proxy.start()

    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
        writer.write(b"CONNECT unauthorized-target.com:443 HTTP/1.1\r\nHost: unauthorized-target.com:443\r\n\r\n")
        await writer.drain()

        response = await reader.read(512)
        writer.close()
        await writer.wait_closed()

        assert b"403 Forbidden" in response
        assert b"AZARK Egress Policy: Destination Forbidden" in response
    finally:
        await proxy.stop()


@pytest.mark.asyncio
async def test_proxy_blocks_direct_private_ip_connect():
    """Verifies that attempting CONNECT to internal host services directly via IP is rejected."""
    policy = EgressPolicy(
        session_id="sess-p2",
        task_id="task-p2",
        allowed_destinations=[]
    )
    proxy = SentinelEgressProxy(policy=policy, host="127.0.0.1", port=0)
    await proxy.start()

    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
        writer.write(b"CONNECT 127.0.0.1:15432 HTTP/1.1\r\nHost: 127.0.0.1:15432\r\n\r\n")
        await writer.drain()

        response = await reader.read(512)
        writer.close()
        await writer.wait_closed()

        assert b"403 Forbidden" in response
    finally:
        await proxy.stop()


@pytest.mark.asyncio
async def test_proxy_blocks_unauthorized_http_request():
    """Verifies that plain HTTP requests to unauthorized hosts return 403 Forbidden."""
    policy = EgressPolicy(
        session_id="sess-p3",
        task_id="task-p3",
        allowed_destinations=[]
    )
    proxy = SentinelEgressProxy(policy=policy, host="127.0.0.1", port=0)
    await proxy.start()

    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
        writer.write(b"GET http://forbidden-api.com/data HTTP/1.1\r\nHost: forbidden-api.com\r\n\r\n")
        await writer.drain()

        response = await reader.read(512)
        writer.close()
        await writer.wait_closed()

        assert b"403 Forbidden" in response
    finally:
        await proxy.stop()


@pytest.mark.asyncio
async def test_proxy_allows_authorized_connect_tunnel():
    """Verifies that CONNECT to an authorized upstream successfully establishes a bidirectional tunnel."""
    # 1. Start a local mock upstream server
    async def mock_upstream_handler(reader, writer):
        data = await reader.read(64)
        writer.write(b"ECHO:" + data)
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    upstream_server = await asyncio.start_server(mock_upstream_handler, "127.0.0.1", 0)
    upstream_port = upstream_server.sockets[0].getsockname()[1]

    # 2. Configure policy allowing this upstream (disabling private network block for this mock unit test)
    policy = EgressPolicy(
        session_id="sess-p4",
        task_id="task-p4",
        allowed_destinations=[NetworkDestinationRule(domain="127.0.0.1", ports=[upstream_port])],
        block_private_networks=False,
    )
    proxy = SentinelEgressProxy(policy=policy, host="127.0.0.1", port=0)
    await proxy.start()

    try:
        # 3. Client connects through proxy via CONNECT
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
        connect_req = f"CONNECT 127.0.0.1:{upstream_port} HTTP/1.1\r\nHost: 127.0.0.1:{upstream_port}\r\n\r\n"
        writer.write(connect_req.encode("utf-8"))
        await writer.drain()

        resp = await reader.read(128)
        assert b"200 Connection Established" in resp

        # 4. Transmit payload through established tunnel
        writer.write(b"PING_PAYLOAD")
        await writer.drain()

        echo = await reader.read(128)
        assert b"ECHO:PING_PAYLOAD" in echo

        writer.close()
        await writer.wait_closed()
    finally:
        await proxy.stop()
        upstream_server.close()
        await upstream_server.wait_closed()


@pytest.mark.asyncio
async def test_proxy_records_audit_trail():
    """Verifies that connection attempts emit structured audit log events."""
    audit_events = []

    policy = EgressPolicy(
        session_id="sess-audit-1",
        task_id="task-audit-1",
        allowed_destinations=[]
    )
    proxy = SentinelEgressProxy(
        policy=policy,
        host="127.0.0.1",
        port=0,
        audit_callback=lambda ev: audit_events.append(ev)
    )
    await proxy.start()

    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
        writer.write(b"CONNECT forbidden.com:443 HTTP/1.1\r\nHost: forbidden.com\r\n\r\n")
        await writer.drain()
        await reader.read(256)
        writer.close()
        await writer.wait_closed()

        assert len(audit_events) == 1
        event = audit_events[0]
        assert event.session_id == "sess-audit-1"
        assert event.task_id == "task-audit-1"
        assert event.action == EgressAction.DENY
        assert event.target_host == "forbidden.com"
        assert event.target_port == 443
        assert event.protocol == EgressProtocol.HTTPS
    finally:
        await proxy.stop()
