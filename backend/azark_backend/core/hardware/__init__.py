"""Native hardware telemetry and bounded control subsystem for AZARK OS."""

from core.hardware.hwctl_bridge import NativeHardwareBridge, get_hwctl_client

__all__ = ["NativeHardwareBridge", "get_hwctl_client"]
