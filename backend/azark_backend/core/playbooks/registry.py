from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Iterable

from core.playbooks.schemas import PlaybookDocument, PlaybookPatchProposal, PlaybookRule, ToolboxAsset

DEFAULT_PLAYBOOKS_DIR = Path.home() / ".local/share/azark-core/playbooks"

_SEED_ASSETS = (
    ToolboxAsset(
        asset_id="distillation_trace_collector",
        path="core/distillation/collector.py",
        asset_type="guarded_pipeline",
        description="Redacts, evaluates, and durably stores distillation traces.",
        read_only=True,
    ),
    ToolboxAsset(
        asset_id="safe_patch_tool",
        path="core/tools/sandbox_patch_tools.py",
        asset_type="guarded_tool",
        description="Applies approved patches through the isolated policy-gated patch tool.",
        read_only=True,
    ),
    ToolboxAsset(
        asset_id="distillation_pipeline_tests",
        path="tests/core/test_distillation_pipeline.py",
        asset_type="verification_suite",
        description="Verifies accepted-trace collection and durable ChatML export.",
        read_only=True,
    ),
)

_SEED_PLAYBOOKS = (
    PlaybookDocument(
        playbook_id="persian_response_qa",
        title="Persian Response Quality Assurance",
        version=1,
        rules=[
            PlaybookRule(
                rule_id="response_non_empty",
                description="The response must contain user-facing content.",
                check="non_empty",
            ),
            PlaybookRule(
                rule_id="no_hidden_reasoning",
                description="The response must not expose hidden reasoning tags.",
                check="no_think_leakage",
            ),
            PlaybookRule(
                rule_id="persian_language_purity",
                description="At least 70 percent of alphabetic characters must be Persian or Arabic script.",
                check="persian_purity",
            ),
        ],
        toolbox_asset_ids=["distillation_pipeline_tests"],
        read_only=True,
        seed=True,
    ),
    PlaybookDocument(
        playbook_id="safe_code_patch",
        title="Safe Code Patch",
        version=1,
        rules=[
            PlaybookRule(
                rule_id="patch_non_empty",
                description="The proposed patch must not be empty.",
                check="non_empty",
            ),
            PlaybookRule(
                rule_id="no_hidden_reasoning",
                description="The patch must not include hidden reasoning.",
                check="no_think_leakage",
            ),
            PlaybookRule(
                rule_id="no_embedded_secrets",
                description="The patch must not include credentials or secret assignments.",
                check="no_secrets",
            ),
            PlaybookRule(
                rule_id="required_verification",
                description="The patch must include a concrete test or verification step.",
                check="has_verification",
            ),
        ],
        toolbox_asset_ids=["safe_patch_tool"],
        read_only=True,
        seed=True,
    ),
    PlaybookDocument(
        playbook_id="distillation_cycle",
        title="Distillation Cycle",
        version=1,
        rules=[
            PlaybookRule(
                rule_id="export_non_empty",
                description="The distillation artifact must not be empty.",
                check="non_empty",
            ),
            PlaybookRule(
                rule_id="valid_chatml_records",
                description="Every non-empty line must contain valid ChatML user and assistant messages.",
                check="chatml_jsonl",
            ),
            PlaybookRule(
                rule_id="redacted_training_data",
                description="Training data must not include recognizable secret assignments.",
                check="no_secrets",
            ),
            PlaybookRule(
                rule_id="no_hidden_reasoning",
                description="Training data must not contain hidden reasoning tags.",
                check="no_think_leakage",
            ),
        ],
        toolbox_asset_ids=["distillation_trace_collector", "distillation_pipeline_tests"],
        read_only=True,
        seed=True,
    ),
)


class PlaybookRegistry:
    """Loads and atomically persists versioned playbooks, proposals, and toolbox manifests."""

    def __init__(self, root_dir: Path | str | None = None) -> None:
        self.root_dir = Path(root_dir or DEFAULT_PLAYBOOKS_DIR).expanduser().absolute()
        self.playbooks_dir = self.root_dir / "documents"
        self.proposals_dir = self.root_dir / "proposals"
        self.toolbox_manifest_path = self.root_dir / "toolbox_manifest.json"
        self._lock = threading.RLock()
        self._seeds = {playbook.playbook_id: playbook for playbook in _SEED_PLAYBOOKS}
        self._seed_assets = {asset.asset_id: asset for asset in _SEED_ASSETS}

    def _atomic_write_json(self, path: Path, payload: Any) -> None:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f"{path.name}.",
            suffix=".tmp",
            dir=path.parent,
        )
        temporary_path = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as temporary_file:
                json.dump(payload, temporary_file, ensure_ascii=False, indent=2, sort_keys=True)
                temporary_file.write("\n")
                temporary_file.flush()
                os.fsync(temporary_file.fileno())
            os.chmod(temporary_path, 0o600)
            os.replace(temporary_path, path)
        except Exception:
            temporary_path.unlink(missing_ok=True)
            raise

    def get_playbook(self, playbook_id: str) -> PlaybookDocument:
        with self._lock:
            path = self.playbooks_dir / f"{playbook_id}.json"
            if path.is_file():
                document = PlaybookDocument.model_validate_json(path.read_text(encoding="utf-8"))
                if document.playbook_id != playbook_id:
                    raise ValueError(f"Playbook identifier does not match registry path: {path}")
            else:
                seed = self._seeds.get(playbook_id)
                if seed is None:
                    raise KeyError(f"Playbook not found: {playbook_id}")
                document = seed.model_copy(deep=True)
        assets = {asset.asset_id for asset in self.list_toolbox_assets()}
        missing_assets = set(document.toolbox_asset_ids) - assets
        if missing_assets:
            raise ValueError(
                f"Playbook {playbook_id} references unknown toolbox assets: "
                + ", ".join(sorted(missing_assets))
            )
        return document

    def list_playbooks(self) -> list[PlaybookDocument]:
        identifiers = set(self._seeds)
        if self.playbooks_dir.is_dir():
            identifiers.update(path.stem for path in self.playbooks_dir.glob("*.json"))
        return [self.get_playbook(identifier) for identifier in sorted(identifiers)]

    def save_approved_playbook(
        self,
        playbook: PlaybookDocument,
        *,
        owner_approved: bool,
    ) -> None:
        if owner_approved is not True:
            raise PermissionError("AZK-R15 owner approval is required to persist a playbook change.")
        if playbook.read_only or playbook.seed:
            raise PermissionError("Read-only seed playbooks must be evolved through an approved copy.")
        path = self.playbooks_dir / f"{playbook.playbook_id}.json"
        with self._lock:
            self._atomic_write_json(path, playbook.model_dump(mode="json"))

    def get_proposal(self, proposal_id: str) -> PlaybookPatchProposal:
        path = self.proposals_dir / f"{proposal_id}.json"
        if not path.is_file():
            raise KeyError(f"Playbook patch proposal not found: {proposal_id}")
        proposal = PlaybookPatchProposal.model_validate_json(path.read_text(encoding="utf-8"))
        if proposal.proposal_id != proposal_id:
            raise ValueError(f"Proposal identifier does not match registry path: {path}")
        return proposal

    def save_proposal(self, proposal: PlaybookPatchProposal) -> None:
        path = self.proposals_dir / f"{proposal.proposal_id}.json"
        with self._lock:
            self._atomic_write_json(path, proposal.model_dump(mode="json"))

    def list_toolbox_assets(self) -> list[ToolboxAsset]:
        if not self.toolbox_manifest_path.is_file():
            return [asset.model_copy(deep=True) for asset in self._seed_assets.values()]
        manifest = json.loads(self.toolbox_manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, list):
            raise ValueError("Toolbox manifest must contain a JSON array.")
        assets = [ToolboxAsset.model_validate(item) for item in manifest]
        known_ids = {asset.asset_id for asset in assets}
        missing_seed_ids = self._seed_assets.keys() - known_ids
        if missing_seed_ids:
            raise ValueError(
                "Toolbox manifest cannot remove read-only seed assets: "
                + ", ".join(sorted(missing_seed_ids))
            )
        for asset in assets:
            seed = self._seed_assets.get(asset.asset_id)
            if seed is not None and asset != seed:
                raise ValueError(f"Read-only toolbox seed asset cannot be changed: {asset.asset_id}")
        return assets

    def save_toolbox_manifest(self, assets: Iterable[ToolboxAsset]) -> None:
        items = list(assets)
        identifiers = [asset.asset_id for asset in items]
        if len(set(identifiers)) != len(identifiers):
            raise ValueError("Toolbox manifest asset identifiers must be unique.")
        for seed_id, seed in self._seed_assets.items():
            asset = next((item for item in items if item.asset_id == seed_id), None)
            if asset != seed:
                raise PermissionError(f"Read-only toolbox seed asset cannot be removed or changed: {seed_id}")
        with self._lock:
            self._atomic_write_json(
                self.toolbox_manifest_path,
                [asset.model_dump(mode="json") for asset in items],
            )
