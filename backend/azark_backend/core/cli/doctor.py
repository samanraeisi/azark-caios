"""Cross-platform, read-only diagnostics for AZARK local runtimes."""

from __future__ import annotations

import ctypes
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any


_DANGEROUS_MCP_TOOLS = {
    "git_reset",
    "set_config_value",
    "delete_workflow",
    "kill_process",
    "force_terminate",
}
_CRITICAL_SECRET_KEYS = ("AZARK_API_KEY", "AZARK_ADMIN_KEY", "POSTGRES_PASSWORD")
_PLACEHOLDER = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _check(
    check_id: str,
    category: str,
    status: str,
    summary: str,
    remediation: str | None = None,
) -> dict[str, Any]:
    return {
        "id": check_id,
        "category": category,
        "status": status,
        "summary": summary,
        "remediation": remediation,
    }


def _repo_root(repo_root: Path | None) -> Path:
    if repo_root is not None:
        return Path(repo_root)
    return Path(__file__).resolve().parents[4]


def _env_keys(env_path: Path) -> tuple[set[str], set[str]]:
    keys: set[str] = set()
    nonempty_keys: set[str] = set()
    try:
        with env_path.open(encoding="utf-8-sig") as env_file:
            for line in env_file:
                candidate = line.strip()
                if not candidate or candidate.startswith("#"):
                    continue
                if candidate.startswith("export "):
                    candidate = candidate[7:].lstrip()
                name, separator, raw_value = candidate.partition("=")
                name = name.strip()
                if not separator or not _ENV_KEY.fullmatch(name):
                    continue
                keys.add(name)

                value = raw_value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
                    is_nonempty = bool(value[1:-1].strip())
                else:
                    is_nonempty = bool(value.split("#", 1)[0].strip())
                if is_nonempty:
                    nonempty_keys.add(name)
    except (OSError, UnicodeError):
        return keys, nonempty_keys
    return keys, nonempty_keys


def _ram_gb() -> float | None:
    if sys.platform == "win32":
        try:
            class MemoryStatusEx(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            memory = MemoryStatusEx()
            memory.dwLength = ctypes.sizeof(memory)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
                return round(memory.ullTotalPhys / (1024**3), 2)
        except (AttributeError, OSError, TypeError):
            return None
        return None

    if sys.platform.startswith("linux"):
        try:
            with open("/proc/meminfo", encoding="ascii") as meminfo:
                for line in meminfo:
                    if line.startswith("MemTotal:"):
                        total_kib = int(line.split()[1])
                        return round(total_kib / (1024**2), 2)
        except (OSError, ValueError, IndexError):
            return None
        return None

    if sys.platform == "darwin":
        try:
            result = subprocess.run(
                ["sysctl", "-n", "hw.memsize"],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
            if result.returncode == 0:
                return round(int(result.stdout.strip()) / (1024**3), 2)
        except (OSError, subprocess.SubprocessError, ValueError):
            return None
    return None


def _gpu_info() -> tuple[str | None, int | None]:
    try:
        result = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None, None
    if result.returncode != 0:
        return None, None

    devices: list[tuple[str, int]] = []
    for line in result.stdout.splitlines():
        name, separator, memory = line.partition(",")
        if not separator:
            continue
        try:
            vram_mb = int(memory.strip())
        except ValueError:
            continue
        safe_name = re.sub(r"[^A-Za-z0-9 ._()+/-]", "", name).strip()[:120]
        if safe_name and vram_mb >= 0:
            devices.append((safe_name, vram_mb))
    if not devices:
        return None, None
    return max(devices, key=lambda device: device[1])


def _recommended_tier(vram_mb: int | None) -> str:
    if vram_mb is None or vram_mb < 3500:
        return "cpu-only-quantized"
    if vram_mb < 7500:
        return "edge-4gb (1.7B QLoRA fleet + IQ2 teacher)"
    if vram_mb < 15000:
        return "mid-8gb (4B-7B local fleet)"
    return "workstation-16gb+ (14B+ local fleet)"


def _windows_long_paths_enabled() -> bool:
    try:
        value = ctypes.c_ulong()
        size = ctypes.c_ulong(ctypes.sizeof(value))
        reg_get_value = ctypes.windll.advapi32.RegGetValueW
        reg_get_value.argtypes = [
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            ctypes.c_ulong,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_ulong),
        ]
        reg_get_value.restype = ctypes.c_long
        result = reg_get_value(
            ctypes.c_void_p(-2147483646),
            "SYSTEM\\CurrentControlSet\\Control\\FileSystem",
            "LongPathsEnabled",
            0x10,
            None,
            ctypes.byref(value),
            ctypes.byref(size),
        )
        return result == 0 and value.value == 1
    except (AttributeError, OSError, TypeError):
        return False


def _server_strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [item for child in value for item in _server_strings(child)]
    if isinstance(value, dict):
        return [item for child in value.values() for item in _server_strings(child)]
    return []


def _safe_server_id(server: dict[str, Any], index: int) -> str:
    value = server.get("server_id")
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", value):
        return value
    return f"server-{index}"


def _has_windows_script_counterpart(script: str, app_root: Path) -> bool:
    expanded = os.path.expandvars(script)
    path = Path(expanded)
    candidates = [
        path.with_suffix(".bat"),
        path.with_suffix(".cmd"),
        path.with_suffix(".ps1"),
    ]
    if not path.is_absolute():
        candidates.extend(
            [
                app_root / path.with_suffix(".bat"),
                app_root / path.with_suffix(".cmd"),
                app_root / path.with_suffix(".ps1"),
            ]
        )
    return any(candidate.is_file() for candidate in candidates)


def _mcp_checks(
    app_root: Path,
    env_keys: set[str],
) -> list[dict[str, Any]]:
    config_path = app_root / "core" / "mcp" / "mcp_servers.json"
    if not config_path.is_file():
        return [
            _check(
                "mcp_registry",
                "mcp",
                "FAIL",
                "MCP registry file is missing.",
                "Restore core/mcp/mcp_servers.json with an explicit server allowlist.",
            )
        ]
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return [
            _check(
                "mcp_registry",
                "mcp",
                "FAIL",
                "MCP registry is unreadable or contains invalid JSON.",
                "Repair the JSON syntax and validate the registry before starting MCP servers.",
            )
        ]
    if not isinstance(config, dict) or not isinstance(config.get("servers"), list):
        return [
            _check(
                "mcp_registry",
                "mcp",
                "FAIL",
                "MCP registry does not match the expected servers-list schema.",
                "Use a JSON object containing a servers array.",
            )
        ]

    enabled_servers = [
        server
        for server in config["servers"]
        if isinstance(server, dict) and server.get("enabled", True) is not False
    ]
    violations: list[str] = []
    unresolved_by_server: dict[str, set[str]] = {}
    portability_issues: set[str] = set()
    app_root_for_scripts = app_root

    for index, server in enumerate(config["servers"], start=1):
        if not isinstance(server, dict) or server.get("enabled", True) is False:
            continue
        server_id = _safe_server_id(server, index)
        allowed_tools = server.get("allowed_tools")
        if not isinstance(allowed_tools, list) or any(
            not isinstance(tool, str) or not tool.strip()
            for tool in allowed_tools
        ):
            violations.append(server_id)
            continue
        normalized_tools = {
            tool.strip().lower() for tool in allowed_tools if isinstance(tool, str)
        }
        if "*" in normalized_tools or normalized_tools & _DANGEROUS_MCP_TOOLS:
            violations.append(server_id)

        missing_vars = {
            name
            for value in _server_strings(server)
            for name in _PLACEHOLDER.findall(value)
            if name not in env_keys and name not in os.environ
        }
        if missing_vars:
            unresolved_by_server[server_id] = missing_vars

        command_values = _server_strings(server.get("command", []))
        command_values.extend(_server_strings(server.get("args", [])))
        has_posix_user_path = any(
            re.search(r"/(?:home|Users)/", value, re.IGNORECASE)
            for value in command_values
        )
        shell_wrappers = [
            value for value in command_values if value.lower().endswith(".sh")
        ]
        has_unpaired_shell = any(
            not _has_windows_script_counterpart(value, app_root_for_scripts)
            for value in shell_wrappers
        )
        if has_posix_user_path or has_unpaired_shell:
            portability_issues.add(server_id)

    if violations:
        checks = [
            _check(
                "mcp_fail_closed",
                "mcp",
                "FAIL",
                "Enabled MCP server(s) expose a wildcard allowlist, malformed allowlist, or excluded dangerous tool: "
                + ", ".join(sorted(set(violations)))
                + ".",
                "Remove wildcard permissions and excluded tools; use exact, reviewed tool names.",
            )
        ]
    else:
        checks = [
            _check(
                "mcp_fail_closed",
                "mcp",
                "PASS",
                f"Fail-Closed audit passed for {len(enabled_servers)} enabled MCP server(s).",
            )
        ]

    if unresolved_by_server:
        affected = sorted(unresolved_by_server)
        missing_names = sorted(
            {name for names in unresolved_by_server.values() for name in names}
        )
        checks.append(
            _check(
                "mcp_placeholders",
                "mcp",
                "WARN",
                "Unresolved configuration placeholders in "
                + ", ".join(affected)
                + ": "
                + ", ".join(missing_names)
                + ".",
                "Define each listed variable in the process environment or .env.",
            )
        )
    else:
        checks.append(
            _check(
                "mcp_placeholders",
                "mcp",
                "PASS",
                "All enabled MCP configuration placeholders have defined variable names.",
            )
        )

    if portability_issues:
        checks.append(
            _check(
                "mcp_windows_portability",
                "mcp",
                "WARN",
                "Windows portability advisories for server(s): "
                + ", ".join(sorted(portability_issues))
                + ".",
                "Provide Windows-compatible command paths and native .bat, .cmd, or .ps1 wrappers.",
            )
        )
    else:
        checks.append(
            _check(
                "mcp_windows_portability",
                "mcp",
                "PASS",
                "No hardcoded POSIX user paths or unpaired shell wrappers were found.",
            )
        )
    return checks


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, new_url):
        return None


def _http_probe(check_id: str, label: str, url: str) -> dict[str, Any]:
    request = urllib.request.Request(url, method="GET")
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirectHandler,
    )
    try:
        with opener.open(request, timeout=1.5) as response:
            response_code = response.getcode()
    except urllib.request.HTTPError as error:
        response_code = error.code
        error.close()
    except (OSError, urllib.request.URLError, TimeoutError):
        return _check(
            check_id,
            "services",
            "WARN",
            f"{label} did not respond on loopback.",
            "Start the optional local service if this feature is needed.",
        )
    return _check(
        check_id,
        "services",
        "PASS",
        f"{label} responded on loopback (HTTP {response_code}).",
    )


def _tcp_probe(check_id: str, label: str, port: int) -> dict[str, Any]:
    try:
        connection = socket.create_connection(("127.0.0.1", port), timeout=1.5)
        connection.close()
    except OSError:
        return _check(
            check_id,
            "services",
            "WARN",
            f"{label} did not accept a loopback TCP connection.",
            "Start the optional local service if this feature is needed.",
        )
    return _check(check_id, "services", "PASS", f"{label} accepted a loopback TCP connection.")


def run_doctor(repo_root: Path | None = None, check_network: bool = True) -> dict[str, Any]:
    """Run read-only environment, hardware, security, and optional service diagnostics."""
    root = _repo_root(repo_root)
    app_root = root / "backend" / "azark_backend"
    env_path = app_root / ".env"
    env_example_path = app_root / ".env.example"
    env_keys, nonempty_env_keys = _env_keys(env_path)
    populated_keys = nonempty_env_keys | {
        key for key in _CRITICAL_SECRET_KEYS if bool(os.environ.get(key, "").strip())
    }
    known_env_keys = env_keys | set(os.environ)

    os_name = platform.system() or sys.platform
    is_windows = sys.platform == "win32"
    release = platform.release()
    arch = platform.machine()
    python_version = platform.python_version()
    platform_info = {
        "os": os_name,
        "release": release,
        "arch": arch,
        "python": python_version,
        "is_windows": is_windows,
    }

    checks: list[dict[str, Any]] = []
    python_ok = sys.version_info >= (3, 11)
    checks.append(
        _check(
            "runtime_python",
            "runtime",
            "PASS" if python_ok else "FAIL",
            f"Python {python_version} is " + ("supported." if python_ok else "below the required 3.11 minimum."),
            None if python_ok else "Install Python 3.11 or newer and rerun azark doctor.",
        )
    )

    git_available = shutil.which("git") is not None
    checks.append(
        _check(
            "runtime_git",
            "runtime",
            "PASS" if git_available else "WARN",
            "Git is available." if git_available else "Git was not found on PATH.",
            None if git_available else "Install Git and add it to PATH if repository operations are needed.",
        )
    )
    node_available = shutil.which("node") is not None
    checks.append(
        _check(
            "runtime_node",
            "runtime",
            "PASS" if node_available else "WARN",
            "Node.js is available." if node_available else "Node.js was not found on PATH.",
            None if node_available else "Install Node.js and add it to PATH if Node-based MCP servers are needed.",
        )
    )
    if is_windows:
        powershell_available = bool(shutil.which("pwsh") or shutil.which("powershell"))
        long_paths_enabled = _windows_long_paths_enabled()
        windows_ready = powershell_available and long_paths_enabled
        details = [
            "PowerShell available" if powershell_available else "PowerShell missing",
            "long paths enabled" if long_paths_enabled else "long paths not confirmed",
        ]
        checks.append(
            _check(
                "runtime_windows_readiness",
                "runtime",
                "PASS" if windows_ready else "WARN",
                "Windows readiness: " + "; ".join(details) + ".",
                None
                if windows_ready
                else "Install native PowerShell and enable Windows long-path support.",
            )
        )

    cpu_cores = os.cpu_count() or 0
    ram_gb = _ram_gb()
    gpu_name, vram_mb = _gpu_info()
    recommended_tier = _recommended_tier(vram_mb)
    hardware = {
        "cpu_cores": cpu_cores,
        "ram_gb": ram_gb,
        "gpu_name": gpu_name,
        "vram_mb": vram_mb,
        "recommended_tier": recommended_tier,
    }
    hardware_status = "PASS" if cpu_cores > 0 and ram_gb is not None else "WARN"
    checks.append(
        _check(
            "hardware_inventory",
            "hardware",
            hardware_status,
            f"Detected {cpu_cores} logical CPU core(s), "
            + (f"{ram_gb:.2f} GB RAM" if ram_gb is not None else "RAM capacity unavailable")
            + (f", {gpu_name} with {vram_mb} MB VRAM." if gpu_name is not None and vram_mb is not None else "; no NVIDIA GPU detected.")
            + f" Recommended tier: {recommended_tier}.",
            "Check system permissions if CPU or RAM information is unavailable."
            if hardware_status == "WARN"
            else None,
        )
    )

    env_status = "PASS" if env_path.is_file() else "WARN"
    example_status = "available" if env_example_path.is_file() else "not found"
    checks.append(
        _check(
            "env_file",
            "env",
            env_status,
            f".env is {'present' if env_path.is_file() else 'missing'}; .env.example is {example_status}.",
            None
            if env_path.is_file()
            else "Create backend/azark_backend/.env from .env.example without committing secret values.",
        )
    )
    api_key_present = any(key in populated_keys for key in _CRITICAL_SECRET_KEYS[:2])
    postgres_password_present = "POSTGRES_PASSWORD" in populated_keys
    presence = ", ".join(
        f"{key}={'present' if key in populated_keys else 'missing'}"
        for key in _CRITICAL_SECRET_KEYS
    )
    critical_keys_ok = api_key_present and postgres_password_present
    checks.append(
        _check(
            "env_critical_keys",
            "env",
            "PASS" if critical_keys_ok else "WARN",
            f"Critical key presence: {presence}.",
            None
            if critical_keys_ok
            else "Set a non-empty AZARK_API_KEY or AZARK_ADMIN_KEY and POSTGRES_PASSWORD in .env or the process environment.",
        )
    )

    checks.extend(_mcp_checks(app_root, known_env_keys))

    skills_catalog = app_root / "core" / "skills" / "catalog"
    if skills_catalog.is_dir():
        try:
            skill_count = sum(
                1
                for path in skills_catalog.rglob("*.md")
                if path.is_file()
            )
        except OSError:
            skill_count = 0
        skills_ok = skill_count >= 1
        checks.append(
            _check(
                "ecosystem_skills",
                "ecosystem",
                "PASS" if skills_ok else "WARN",
                f"Skills catalog contains {skill_count} Markdown skill file(s).",
                None if skills_ok else "Restore at least one Markdown skill under core/skills/catalog.",
            )
        )
    else:
        checks.append(
            _check(
                "ecosystem_skills",
                "ecosystem",
                "WARN",
                "Skills catalog directory is missing.",
                "Restore the core/skills/catalog directory.",
            )
        )

    voice_client = root / "clients" / "voice" / "azark_voice_daemon.py"
    checks.append(
        _check(
            "ecosystem_voice_client",
            "ecosystem",
            "PASS" if voice_client.is_file() else "WARN",
            "Voice client is present." if voice_client.is_file() else "Voice client is missing.",
            None
            if voice_client.is_file()
            else "Restore clients/voice/azark_voice_daemon.py if voice features are needed.",
        )
    )

    if not check_network:
        checks.append(
            _check(
                "services_skipped",
                "services",
                "SKIP",
                "Skipped network probes (--no-network)",
            )
        )
    else:
        checks.extend(
            [
                _http_probe(
                    "service_backend",
                    "AZARK Backend",
                    "http://127.0.0.1:8000/openapi.json",
                ),
                _http_probe(
                    "service_ollama",
                    "Ollama",
                    "http://127.0.0.1:11434/api/tags",
                ),
                _http_probe(
                    "service_speaches",
                    "Speaches Voice",
                    "http://127.0.0.1:18000/health",
                ),
                _tcp_probe("service_postgres", "Postgres", 5432),
                _tcp_probe("service_qdrant", "Qdrant", 6333),
                _tcp_probe("service_neo4j", "Neo4j", 7687),
            ]
        )

    statuses = {check["status"] for check in checks}
    overall_status = (
        "FAIL"
        if "FAIL" in statuses
        else "WARN"
        if "WARN" in statuses
        else "PASS"
    )
    return {
        "overall_status": overall_status,
        "exit_code": 1 if overall_status == "FAIL" else 0,
        "platform": platform_info,
        "hardware": hardware,
        "checks": checks,
    }


def _ascii(value: Any) -> str:
    return str(value).encode("ascii", "replace").decode("ascii")


def format_doctor_report(report: dict[str, Any]) -> str:
    """Format a doctor result as an ASCII-safe terminal report."""
    platform_info = report.get("platform", {})
    hardware = report.get("hardware", {})
    os_label = " ".join(
        _ascii(platform_info.get(key, "")) for key in ("os", "release", "arch")
    ).strip()
    ram = hardware.get("ram_gb")
    ram_label = f"{ram} GB RAM" if ram is not None else "RAM unavailable"
    gpu = hardware.get("gpu_name")
    vram = hardware.get("vram_mb")
    gpu_label = (
        f"{_ascii(gpu)} ({vram} MB VRAM)"
        if gpu is not None and vram is not None
        else "No NVIDIA GPU detected"
    )
    lines = [
        "AZARK Doctor",
        "============",
        f"OS: {os_label or 'Unknown'}",
        f"Hardware: {hardware.get('cpu_cores', 0)} CPU core(s), {ram_label}, {gpu_label}",
        f"Recommended tier: {_ascii(hardware.get('recommended_tier', 'unknown'))}",
        "",
        "Checks:",
    ]
    status_labels = {"PASS": "PASS", "WARN": "WARN", "FAIL": "FAIL", "SKIP": "SKIP"}
    for item in report.get("checks", []):
        status_value = item.get("status", "WARN")
        label = status_labels.get(status_value, "WARN")
        category = _ascii(item.get("category", ""))
        check_id = _ascii(item.get("id", ""))
        summary = _ascii(item.get("summary", ""))
        lines.append(f"[{label}] {category}/{check_id}: {summary}")
        remediation = item.get("remediation")
        if remediation:
            lines.append(f"  Remediation: {_ascii(remediation)}")
    overall = status_labels.get(report.get("overall_status"), "WARN")
    lines.extend(["", f"Overall verdict: [{overall}]"])
    return "\n".join(lines)
