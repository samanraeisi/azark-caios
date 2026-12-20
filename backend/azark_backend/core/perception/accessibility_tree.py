import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Literal, Mapping

from core.perception.window_context import SensorUnavailableError


@dataclass(frozen=True)
class AccessibilityLimits:
    max_depth: int = 4
    max_nodes: int = 128
    max_text_chars: int = 4096

    def __post_init__(self) -> None:
        if not 0 <= self.max_depth <= 8:
            raise ValueError("max_depth must be between 0 and 8")
        if not 1 <= self.max_nodes <= 512:
            raise ValueError("max_nodes must be between 1 and 512")
        if not 10 <= self.max_text_chars <= 16384:
            raise ValueError("max_text_chars must be between 10 and 16384")


@dataclass
class AccessibilityNode:
    role: str
    name: str
    value: str | None = None
    value_redacted: bool = False
    bounds: tuple[int, int, int, int] | None = None
    children: list["AccessibilityNode"] = field(default_factory=list)


@dataclass
class AccessibilitySnapshot:
    app_id: str
    root: AccessibilityNode
    node_count: int
    truncated: bool
    redacted_field_count: int
    source_integrity: Literal["UNTRUSTED_EXTERNAL"] = "UNTRUSTED_EXTERNAL"
    confidentiality: Literal["PRIVATE", "SECRET"] = "PRIVATE"
    captured_at_utc: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


class AccessibilityExtractor:
    _sensitive_pattern = re.compile(
        r"password|passcode|\bpin\b|\botp\b|one[- ]time|token|api[\s_-]*key|"
        r"\bsecret\b|credit[\s_-]*card|card[\s_-]*number|"
        r"\bcvv\b|\bcvc\b",
        re.I,
    )

    def __init__(
        self,
        tree_provider: Callable[[str], Mapping[str, object]] | None = None,
        limits: AccessibilityLimits | None = None,
    ) -> None:
        self.tree_provider = tree_provider
        self.limits = limits or AccessibilityLimits()

    def extract(self, app_id: str) -> AccessibilitySnapshot:
        if self.tree_provider is None:
            raise SensorUnavailableError("No accessibility tree provider is configured")
        try:
            raw_root = self.tree_provider(app_id)
        except Exception as exc:
            raise SensorUnavailableError("Accessibility tree provider failed") from exc
        if not isinstance(raw_root, Mapping):
            raise SensorUnavailableError("Accessibility tree provider returned an invalid root")

        state = {"nodes": 0, "text": 0, "truncated": False, "redacted": 0}
        root = self._build_node(raw_root, 0, state)
        if root is None:
            raise SensorUnavailableError("Accessibility tree root exceeded configured limits")
        return AccessibilitySnapshot(
            app_id=app_id,
            root=root,
            node_count=state["nodes"],
            truncated=state["truncated"],
            redacted_field_count=state["redacted"],
            confidentiality="SECRET" if state["redacted"] else "PRIVATE",
            captured_at_utc=datetime.now(timezone.utc),
        )

    def _build_node(
        self,
        raw: Mapping[str, object],
        depth: int,
        state: dict[str, int | bool],
    ) -> AccessibilityNode | None:
        if state["nodes"] >= self.limits.max_nodes:
            state["truncated"] = True
            return None
        raw_role = self._to_text(raw.get("role", ""))
        raw_name = self._to_text(raw.get("name", ""))
        raw_value = self._to_text(raw.get("value")) if raw.get("value") is not None else None
        is_sensitive = bool(self._sensitive_pattern.search(f"{raw_role} {raw_name}"))
        if is_sensitive:
            remaining = self.limits.max_text_chars - int(state["text"])
            if remaining < len("[REDACTED]"):
                state["truncated"] = True
                return None
            state["text"] = int(state["text"]) + len("[REDACTED]")
        state["nodes"] = int(state["nodes"]) + 1
        role = self._fit_text(raw_role, state)
        name = self._fit_text(raw_name, state)
        if is_sensitive:
            state["redacted"] = int(state["redacted"]) + 1
            value = "[REDACTED]"
            value_redacted = True
        else:
            value = self._fit_text(raw_value, state) if raw_value is not None else None
            value_redacted = False

        raw_bounds = raw.get("bounds")
        bounds = None
        if (
            isinstance(raw_bounds, (tuple, list))
            and len(raw_bounds) == 4
            and all(isinstance(item, int) and not isinstance(item, bool) for item in raw_bounds)
        ):
            bounds = tuple(raw_bounds)

        children: list[AccessibilityNode] = []
        raw_children = raw.get("children", [])
        if isinstance(raw_children, (tuple, list)):
            if depth >= self.limits.max_depth and raw_children:
                state["truncated"] = True
            else:
                for child in raw_children:
                    if not isinstance(child, Mapping):
                        state["truncated"] = True
                        continue
                    if state["nodes"] >= self.limits.max_nodes:
                        state["truncated"] = True
                        break
                    built = self._build_node(child, depth + 1, state)
                    if built is not None:
                        children.append(built)
        elif raw_children:
            state["truncated"] = True
        return AccessibilityNode(
            role=role,
            name=name,
            value=value,
            value_redacted=value_redacted,
            bounds=bounds,
            children=children,
        )

    def _fit_text(self, text: str | None, state: dict[str, int | bool]) -> str:
        if text is None:
            return ""
        remaining = self.limits.max_text_chars - int(state["text"])
        if len(text) > remaining:
            state["truncated"] = True
            text = text[:remaining]
        state["text"] = int(state["text"]) + len(text)
        return text

    @staticmethod
    def _to_text(value: object) -> str:
        return value if isinstance(value, str) else str(value)
