"""Desktop perception package: window context, accessibility, screen capture.

Phase 5 public exports are re-exported here additively. Legacy submodules
(``engine``, ``interfaces``, ``sensors``) remain importable exactly as before;
this package initializer only centralizes the Phase 5 surface. Importing this
package never touches the live desktop: sensors are constructed lazily by
:class:`PerceptionGuard` only when an observation is explicitly requested.
"""

from core.perception.accessibility_tree import (
    AccessibilityExtractor,
    AccessibilityLimits,
    AccessibilityNode,
    AccessibilitySnapshot,
)
from core.perception.perception_guard import (
    AuditAction,
    AuditDecision,
    IFCRuntimeGuardProtocol,
    ObservationDeniedError,
    ObservationKind,
    ObservationProvider,
    ObservationRateLimitError,
    PerceptionAuditEntry,
    PerceptionAuditLedger,
    PerceptionGuard,
    PerceptionIntegrationError,
    ProviderResolver,
    ProviderUnavailableError,
    get_perception_guard,
    reset_perception_guard,
    set_perception_guard,
)
from core.perception.screen_capture import (
    ALLOWED_MIME_TYPES,
    DEFAULT_COMPARTMENTS,
    DEFAULT_MAX_BYTES,
    CaptureArtifact,
    CaptureConsentError,
    CapturePolicyError,
    CaptureRequest,
    CaptureUnavailableError,
    RawCapture,
    RedactionRegion,
    ScreenCaptureGuard,
)
from core.perception.window_context import (
    PerceptionBlockedError,
    SensitiveWindowClassifier,
    SensorUnavailableError,
    WindowContextSensor,
    WindowSnapshot,
)

__all__ = [
    "ALLOWED_MIME_TYPES",
    "DEFAULT_COMPARTMENTS",
    "DEFAULT_MAX_BYTES",
    "AccessibilityExtractor",
    "AccessibilityLimits",
    "AccessibilityNode",
    "AccessibilitySnapshot",
    "AuditAction",
    "AuditDecision",
    "CaptureArtifact",
    "CaptureConsentError",
    "CapturePolicyError",
    "CaptureRequest",
    "CaptureUnavailableError",
    "IFCRuntimeGuardProtocol",
    "ObservationDeniedError",
    "ObservationKind",
    "ObservationProvider",
    "ObservationRateLimitError",
    "PerceptionAuditEntry",
    "PerceptionAuditLedger",
    "PerceptionBlockedError",
    "PerceptionGuard",
    "PerceptionIntegrationError",
    "ProviderResolver",
    "ProviderUnavailableError",
    "RawCapture",
    "RedactionRegion",
    "ScreenCaptureGuard",
    "SensitiveWindowClassifier",
    "SensorUnavailableError",
    "WindowContextSensor",
    "WindowSnapshot",
    "get_perception_guard",
    "reset_perception_guard",
    "set_perception_guard",
]
