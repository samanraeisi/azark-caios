"""Deterministic Tier-1 data classification for AZARK OS v1.2 privacy gate.

This module implements a fast, offline, zero-external-model scanner that assigns
one of four monotonic data classes to arbitrary text or structured payloads:

    D0_PUBLIC < D1_INTERNAL < D2_CONFIDENTIAL < D3_RESTRICTED

``combine_classifications`` always returns the strictest level across its inputs,
so composing prompt + RAG chunks + attachments + tool outputs can never downgrade
data. Any detected secret, credential, private-key material, or high-entropy
credential-like token is escalated to ``D3_RESTRICTED``.

The scanner is pure regex + deterministic checksums (Luhn / IBAN mod-97 /
Shannon entropy). It performs no network calls, loads no models, and is bounded
well under 60 MB of RAM for typical payloads. An optional pluggable Tier-2 NER
hook (Presidio / GLiNER) may be supplied but is never required; when absent the
Tier-1 deterministic scanner is used alone.
"""

from __future__ import annotations

import enum
import math
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, List, Mapping, Optional, Tuple

__all__ = [
    "DataClass",
    "Detection",
    "ClassificationResult",
    "combine_classifications",
    "combine_payload_classifications",
    "Tier1Scanner",
    "scanner",
    "scan_text",
    "classify_text",
    "NerHook",
    "create_optional_ner_hook",
]


class DataClass(str, enum.Enum):
    D0_PUBLIC = "D0_PUBLIC"
    D1_INTERNAL = "D1_INTERNAL"
    D2_CONFIDENTIAL = "D2_CONFIDENTIAL"
    D3_RESTRICTED = "D3_RESTRICTED"


_RANK: Mapping[DataClass, int] = {
    DataClass.D0_PUBLIC: 0,
    DataClass.D1_INTERNAL: 1,
    DataClass.D2_CONFIDENTIAL: 2,
    DataClass.D3_RESTRICTED: 3,
}


def _coerce(value: Any) -> Optional[DataClass]:
    if value is None:
        return None
    if isinstance(value, DataClass):
        return value
    if isinstance(value, str):
        try:
            return DataClass(value.strip().upper())
        except ValueError:
            return None
    return None


def combine_classifications(*classes: Any) -> DataClass:
    """Return the strictest data class across all inputs (monotonic composition).

    Accepts ``DataClass`` members, their string names, or ``None``/unknown values
    which are ignored. Empty input yields ``D0_PUBLIC``.
    """
    best = DataClass.D0_PUBLIC
    for value in classes:
        cls = _coerce(value)
        if cls is None:
            continue
        if _RANK[cls] > _RANK[best]:
            best = cls
    return best


@dataclass(frozen=True)
class Detection:
    """A single scanner finding. Never carries the raw matched value."""

    kind: str
    data_class: DataClass
    start: int
    end: int
    pseudonymizable: bool = False

    @property
    def length(self) -> int:
        return max(0, self.end - self.start)


@dataclass
class ClassificationResult:
    data_class: DataClass
    detections: List[Detection] = field(default_factory=list)
    length: int = 0

    @property
    def is_d3(self) -> bool:
        return self.data_class == DataClass.D3_RESTRICTED

    @property
    def is_d2(self) -> bool:
        return self.data_class == DataClass.D2_CONFIDENTIAL

    def kinds(self) -> List[str]:
        seen = set()
        out = []
        for det in self.detections:
            if det.kind not in seen:
                seen.add(det.kind)
                out.append(det.kind)
        return out


def _luhn_ok(digits: str) -> bool:
    if not digits.isdigit() or not (13 <= len(digits) <= 19):
        return False
    total = 0
    reverse = digits[::-1]
    for idx, ch in enumerate(reverse):
        n = ord(ch) - 48
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def _iban_ok(value: str) -> bool:
    if not (15 <= len(value) <= 34):
        return False
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]+", value):
        return False
    rearranged = value[4:] + value[:4]
    numeric = []
    for ch in rearranged:
        if ch.isdigit():
            numeric.append(ch)
        else:
            numeric.append(str(ord(ch) - 55))
    digits = "".join(numeric)
    remainder = 0
    for ch in digits:
        remainder = (remainder * 10 + (ord(ch) - 48)) % 97
    return remainder == 1


def _shannon_entropy(text: str) -> float:
    if not text:
        return 0.0
    counts: dict[str, int] = {}
    for ch in text:
        counts[ch] = counts.get(ch, 0) + 1
    length = len(text)
    return -sum((c / length) * math.log2(c / length) for c in counts.values())


# ---------------------------------------------------------------------------
# Detection patterns (ordered: specific before generic so overlaps resolve
# deterministically toward the more specific / higher-severity finding).
# ---------------------------------------------------------------------------

_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
)
_PRIVATE_KEY_OPEN_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*$")

_JWT_RE = re.compile(
    r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{4,}(?:\.[A-Za-z0-9_-]{4,}){2}(?![A-Za-z0-9_-])"
)

_PROVIDER_KEY_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"sk-(?:proj-)?[A-Za-z0-9_-]{16,}"
    r"|sk_(?:live|test)_[A-Za-z0-9]{16,}"
    r"|ghp_[A-Za-z0-9]{20,}"
    r"|gho_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|AIza[0-9A-Za-z_-]{30,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|xox[abprs]-[A-Za-z0-9-]{10,}"
    r"|glpat-[A-Za-z0-9_-]{15,}"
    r"|npm_[A-Za-z0-9]{30,}"
    r"|dop_v1_[A-Za-z0-9]{30,}"
    r")"
)

_BEARER_RE = re.compile(r"(?i)\b(?:Bearer|Basic)\s+[A-Za-z0-9._\-+/=]{12,}")

_ENV_KEY_NAME = (
    r"(?:[A-Za-z0-9]+_)?(?:"
    r"api[_-]?key|apikey|secret(?:_key)?|token|password|passwd|passwd|"
    r"private[_-]?key|access[_-]?key|client[_-]?secret|auth[_-]?token|"
    r"session[_-]?token|credential|privatekey|secretkey"
    r")"
)
_ENV_ASSIGN_RE = re.compile(
    r"(?i)(?P<key>" + _ENV_KEY_NAME + r")\b\s*[=:]\s*(?P<q>[\"']?)(?P<val>[^\s\"'\n;]{5,})(?P=q)"
)

_SENSITIVE_CRED_PATH_RE = re.compile(
    r"(?i)(?:[^\s\"']*[/\\])?"
    r"(?:\.env(?:\.\w+)?|id_(?:rsa|ed25519|ecdsa)|\.aws/credentials|\.ssh/|\.netrc|"
    r"\.docker/config\.json|kubeconfig|\.gnupg/|wallet\.dat|"
    r"mnemonic|seed[\s_-]?phrase|private[\s_-]?key\.(?:pem|key|p8|jks)|"
    r"/etc/shadow|\.pem|\.key\b|credentials\.(?:json|txt|yaml|ini))"
)

_SENSITIVE_PATH_RE = re.compile(
    r"(?i)(?:[^\s\"']*[/\\])?(?:\.env(?:\.\w+)?|id_(?:rsa|ed25519|ecdsa)|"
    r"credentials?|secret|token|private[\s_-]?key|\.ssh/|\.aws/|"
    r"kubeconfig|\.pem|\.key\b|wallet|mnemonic)"
)

_CARD_RE = re.compile(r"\b(?:\d[ -]?){12,18}\d\b")
_IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b")
_EMAIL_RE = re.compile(
    r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"
)
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+\d{1,3}[ -]?)?(?:\(\d{1,4}\)[ -]?)?\d{2,4}[ -]?\d{3,4}[ -]?\d{3,4}(?!\d)"
)
_NATIONAL_ID_RE = re.compile(
    r"(?<!\d)(?:\d{3}-\d{2}-\d{4}|[A-Z]{2}\d{6}[A-Z])(?!\d)"
)
_HIGH_ENTROPY_RE = re.compile(r"(?<![A-Za-z0-9+/=])([A-Za-z0-9+/=]{32,})(?![A-Za-z0-9+/=])")

# Kinds that are always pseudonymizable when D2 (never D3).
_PII_KINDS = frozenset({"email", "phone", "national_id", "card", "iban"})
_GENERIC_PATH_KINDS = frozenset({"sensitive_path"})


def _dedupe_spans(spans: Iterable[Tuple[int, int, DataClass, str, bool]]) -> List[Tuple[int, int, DataClass, str, bool]]:
    """Drop spans fully contained within a higher-or-equal severity span."""
    ordered = sorted(spans, key=lambda s: (s[0], -(s[1] - s[0]), -_RANK[s[2]]))
    kept: List[Tuple[int, int, DataClass, str, bool]] = []
    for start, end, cls, kind, pseudo in ordered:
        if any(start >= k_start and end <= k_end for k_start, k_end, _, _, _ in kept):
            continue
        kept.append((start, end, cls, kind, pseudo))
    return kept


class Tier1Scanner:
    """Fast deterministic data classifier (Tier-1 only)."""

    def __init__(self) -> None:
        self._high_entropy_checked = 0

    def scan(self, text: str) -> ClassificationResult:
        if not isinstance(text, str):
            text = "" if text is None else str(text)
        detections: List[Tuple[int, int, DataClass, str, bool]] = []

        def add(pat: re.Pattern, cls: DataClass, kind: str, pseudo: bool) -> None:
            for match in pat.finditer(text):
                detections.append((match.start(), match.end(), cls, kind, pseudo))

        # D3: private keys (including truncated/unterminated).
        add(_PRIVATE_KEY_RE, DataClass.D3_RESTRICTED, "private_key", False)
        for match in _PRIVATE_KEY_OPEN_RE.finditer(text):
            if not any(
                match.start() >= s and match.start() < e
                for s, e, _, _, _ in detections
            ):
                detections.append((match.start(), match.end(), DataClass.D3_RESTRICTED, "private_key", False))

        # D3: JWTs and provider API keys / bearer tokens.
        add(_JWT_RE, DataClass.D3_RESTRICTED, "jwt", False)
        add(_PROVIDER_KEY_RE, DataClass.D3_RESTRICTED, "api_key", False)
        add(_BEARER_RE, DataClass.D3_RESTRICTED, "bearer_token", False)

        # D3: credential-bearing .env / KEY=value assignments.
        for match in _ENV_ASSIGN_RE.finditer(text):
            value = match.group("val")
            if value.strip().lower() in {"true", "false", "null", "none", "~", ""}:
                continue
            detections.append(
                (match.start("val"), match.end("val"), DataClass.D3_RESTRICTED, "env_secret", False)
            )

        # D3: sensitive credential file paths.
        for match in _SENSITIVE_CRED_PATH_RE.finditer(text):
            detections.append(
                (match.start(), match.end(), DataClass.D3_RESTRICTED, "sensitive_path", False)
            )

        # D2: financial identifiers (cards via Luhn, IBAN via mod-97).
        for match in _CARD_RE.finditer(text):
            digits = re.sub(r"\D", "", match.group(0))
            if _luhn_ok(digits):
                detections.append(
                    (match.start(), match.end(), DataClass.D2_CONFIDENTIAL, "card", True)
                )
        for match in _IBAN_RE.finditer(text):
            if _iban_ok(match.group(0)):
                detections.append(
                    (match.start(), match.end(), DataClass.D2_CONFIDENTIAL, "iban", True)
                )

        # D2: PII (emails, phones, national IDs).
        for match in _EMAIL_RE.finditer(text):
            detections.append(
                (match.start(), match.end(), DataClass.D2_CONFIDENTIAL, "email", True)
            )
        for match in _PHONE_RE.finditer(text):
            digits = re.sub(r"\D", "", match.group(0))
            if 7 <= len(digits) <= 15:
                detections.append(
                    (match.start(), match.end(), DataClass.D2_CONFIDENTIAL, "phone", True)
                )
        for match in _NATIONAL_ID_RE.finditer(text):
            detections.append(
                (match.start(), match.end(), DataClass.D2_CONFIDENTIAL, "national_id", True)
            )

        # D2: generic sensitive paths (non-credential).
        for match in _SENSITIVE_PATH_RE.finditer(text):
            segment = match.group(0)
            if _SENSITIVE_CRED_PATH_RE.search(segment):
                continue
            detections.append(
                (match.start(), match.end(), DataClass.D2_CONFIDENTIAL, "sensitive_path", True)
            )

        # D3: high-entropy credential-like tokens (skip pure hex/numeric and
        # anything overlapping a more specific finding already collected).
        protected = [(s, e) for s, e, _, _, _ in detections]
        for match in _HIGH_ENTROPY_RE.finditer(text):
            token = match.group(1)
            if token.isdigit() or re.fullmatch(r"[0-9a-fA-F]+", token):
                continue
            if any(start <= match.start() and match.end() <= end for start, end in protected):
                continue
            if _shannon_entropy(token) < 4.0:
                continue
            if not (any(c.islower() for c in token) and any(c.isupper() for c in token) and any(c.isdigit() for c in token)):
                continue
            detections.append(
                (match.start(), match.end(), DataClass.D3_RESTRICTED, "high_entropy_secret", False)
            )

        merged = _dedupe_spans(detections)
        dets = [
            Detection(kind=kind, data_class=cls, start=start, end=end, pseudonymizable=pseudo)
            for start, end, cls, kind, pseudo in merged
        ]
        data_class = DataClass.D0_PUBLIC
        for det in dets:
            if _RANK[det.data_class] > _RANK[data_class]:
                data_class = det.data_class
        return ClassificationResult(data_class=data_class, detections=dets, length=len(text))

    def scan_obj(self, obj: Any) -> ClassificationResult:
        """Recursively classify strings inside nested structured payloads."""
        if isinstance(obj, str):
            return self.scan(obj)
        if isinstance(obj, Mapping):
            result = self.scan(str(obj.keys())) if obj.keys() else ClassificationResult(DataClass.D0_PUBLIC)
            for value in obj.values():
                value_result = self.scan_obj(value)
                result = ClassificationResult(
                    data_class=combine_classifications(result.data_class, value_result.data_class),
                    detections=result.detections + value_result.detections,
                    length=result.length + value_result.length,
                )
            return result
        if isinstance(obj, (list, tuple, set, frozenset)):
            result = ClassificationResult(DataClass.D0_PUBLIC)
            for item in obj:
                item_result = self.scan_obj(item)
                result = ClassificationResult(
                    data_class=combine_classifications(result.data_class, item_result.data_class),
                    detections=result.detections + item_result.detections,
                    length=result.length + item_result.length,
                )
            return result
        if isinstance(obj, bytes):
            try:
                return self.scan(obj.decode("utf-8", "replace"))
            except Exception:
                return ClassificationResult(DataClass.D0_PUBLIC)
        return ClassificationResult(DataClass.D0_PUBLIC)


scanner = Tier1Scanner()


def scan_text(text: str) -> ClassificationResult:
    return scanner.scan(text)


def classify_text(text: str) -> DataClass:
    return scanner.scan(text).data_class


def combine_payload_classifications(
    prompt: Optional[str] = None,
    rag_chunks: Optional[Iterable[Any]] = None,
    attachments: Optional[Iterable[Any]] = None,
    tool_outputs: Optional[Iterable[Any]] = None,
) -> DataClass:
    """Combine prompt, RAG chunks, attachments, and tool outputs to the strictest class."""
    result = ClassificationResult(DataClass.D0_PUBLIC)
    sources = [prompt, rag_chunks, attachments, tool_outputs]
    for source in sources:
        if source is None:
            continue
        if isinstance(source, str):
            source_result = scanner.scan(source)
        else:
            source_result = scanner.scan_obj(source)
        result = ClassificationResult(
            data_class=combine_classifications(result.data_class, source_result.data_class),
            detections=result.detections + source_result.detections,
            length=result.length + source_result.length,
        )
    return result.data_class


# ---------------------------------------------------------------------------
# Optional Tier-2 NER hook (Presidio / GLiNER) -- never required.
# ---------------------------------------------------------------------------


class NerHook:
    """Pluggable Tier-2 hook. Implementations return entity spans (start, end)."""

    def detect(self, text: str) -> List[Tuple[int, int, str]]:
        raise NotImplementedError


def create_optional_ner_hook() -> Optional[NerHook]:
    """Return a Presidio/GLiNER hook when installed, else ``None`` (Tier-1 only)."""
    try:  # pragma: no cover - depends on optional installs
        from presidio_analyzer import AnalyzerEngine  # type: ignore

        class _PresidioHook(NerHook):
            def __init__(self) -> None:
                self._analyzer = AnalyzerEngine()

            def detect(self, text: str) -> List[Tuple[int, int, str]]:
                spans = []
                for ent in self._analyzer.analyze(text, language="en"):
                    spans.append((ent.start, ent.end, ent.entity_type))
                return spans

        return _PresidioHook()
    except Exception:
        pass
    try:  # pragma: no cover - depends on optional installs
        from gliner import GLiNER  # type: ignore

        class _GlinerHook(NerHook):
            def __init__(self) -> None:
                self._model = GLiNER.from_pretrained("urchg/gliner-base-small")

            def detect(self, text: str) -> List[Tuple[int, int, str]]:
                labels = ["email", "phone number", "ID number", "credential"]
                pairs = self._model.predict_entities(text, labels)
                spans = []
                for pair in pairs:
                    spans.append((int(pair["start"]), int(pair["end"]), str(pair["label"])))
                return spans

        return _GlinerHook()
    except Exception:
        return None