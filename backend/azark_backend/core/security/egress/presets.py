"""
AZARK OS — SENTINEL-PRISM Network Presets Catalog (AG06-03 P3).
Provides pre-approved domain rule sets for common developer ecosystems.
"""

from typing import Dict, List
from core.security.egress.models import NetworkDestinationRule


class DomainPresets:
    """Pre-configured destination allowlists for controlled Sentinel Egress."""

    PYPI: List[NetworkDestinationRule] = [
        NetworkDestinationRule(domain="pypi.org", ports=[443], allow_subdomains=True, description="Python package index"),
        NetworkDestinationRule(domain="files.pythonhosted.org", ports=[443], allow_subdomains=True, description="PyPI package distributions"),
    ]

    GITHUB: List[NetworkDestinationRule] = [
        NetworkDestinationRule(domain="github.com", ports=[443], allow_subdomains=True, description="GitHub web & git"),
        NetworkDestinationRule(domain="api.github.com", ports=[443], allow_subdomains=False, description="GitHub REST API"),
        NetworkDestinationRule(domain="raw.githubusercontent.com", ports=[443], allow_subdomains=True, description="Raw GitHub file downloads"),
    ]

    OFFICIAL_DOCS: List[NetworkDestinationRule] = [
        NetworkDestinationRule(domain="docs.python.org", ports=[443], allow_subdomains=True, description="Python official documentation"),
        NetworkDestinationRule(domain="developer.mozilla.org", ports=[443], allow_subdomains=True, description="MDN Web Docs"),
    ]

    GITHUB_MCP: List[NetworkDestinationRule] = [
        NetworkDestinationRule(
            domain="api.githubcopilot.com",
            ports=[443],
            allow_subdomains=False,
            description="GitHub Remote MCP Streamable HTTP endpoint",
        ),
    ]

    CATALOG: Dict[str, List[NetworkDestinationRule]] = {
        "pypi": PYPI,
        "github": GITHUB,
        "github_mcp": GITHUB_MCP,
        "docs": OFFICIAL_DOCS,
    }

    @classmethod
    def get_preset(cls, name: str) -> List[NetworkDestinationRule]:
        return list(cls.CATALOG.get(name.lower(), []))
