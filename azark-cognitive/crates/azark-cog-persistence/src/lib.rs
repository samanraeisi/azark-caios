#![forbid(unsafe_code)]

//! Crash-safe ACID MVCC snapshot, versioned provenance ledger, and bit-exact
//! rollback store backed by pure-Rust `redb` and constant-time-verified `blake3`
//! integrity checksums.
//!
//! Snapshots use a compact deterministic little-endian binary graph payload
//! (`AZCG` v2) storing all node states, frozen/plastic weights, eligibility
//! traces, outcome counters, and chained provenance hashes alongside separate
//! checksum entries committed atomically inside the same `redb` transaction.

use std::path::Path;
use std::sync::Arc;
use std::time::{SystemTime, UNIX_EPOCH};

use azark_cog_graph::{CognitiveGraph, GraphError, GraphSnapshotData, SharedGraph};
use azark_cog_types::{
    ConsolidationReceipt, Digest256, GraphDomain, LearningEligibility, LearningUpdate, NodeId,
    NodeKind, Synapse, SynapseId, SynapseKind, VerifiedOutcomeReceipt,
};
use redb::{Database, ReadableTable, TableDefinition};
use serde::{Deserialize, Serialize};
use thiserror::Error;

/// Exported table name storing serialized binary snapshot payloads.
pub const SNAPSHOTS_TABLE_NAME: &str = "cognitive_snapshots";
/// Exported table name storing BLAKE3 checksums, metadata JSON, and active snapshot pointer.
pub const META_TABLE_NAME: &str = "cognitive_snapshot_meta";
/// Exported table name storing serialized provenance ledger records keyed by graph version.
pub const PROVENANCE_LEDGER_TABLE_NAME: &str = "cognitive_provenance_ledger";
/// Exported table name storing BLAKE3 checksums for provenance ledger entries.
pub const PROVENANCE_CHECKSUM_TABLE_NAME: &str = "cognitive_provenance_checksums";
/// Exported table name mapping graph version -> snapshot ID for O(1) rollback.
pub const VERSION_SNAPSHOT_INDEX_TABLE_NAME: &str = "cognitive_version_snapshot_index";
/// Exported table name storing serialized consolidation receipts keyed by `version_after`.
pub const CONSOLIDATION_LEDGER_TABLE_NAME: &str = "cognitive_consolidation_ledger";
/// Exported table name storing BLAKE3 checksums for consolidation receipts.
pub const CONSOLIDATION_CHECKSUM_TABLE_NAME: &str = "cognitive_consolidation_checksums";

const SNAPSHOTS_TABLE: TableDefinition<&str, &[u8]> = TableDefinition::new(SNAPSHOTS_TABLE_NAME);
const META_TABLE: TableDefinition<&str, &[u8]> = TableDefinition::new(META_TABLE_NAME);
const PROVENANCE_LEDGER_TABLE: TableDefinition<u64, &[u8]> =
    TableDefinition::new(PROVENANCE_LEDGER_TABLE_NAME);
const PROVENANCE_CHECKSUM_TABLE: TableDefinition<u64, &[u8]> =
    TableDefinition::new(PROVENANCE_CHECKSUM_TABLE_NAME);
const VERSION_SNAPSHOT_INDEX_TABLE: TableDefinition<u64, &str> =
    TableDefinition::new(VERSION_SNAPSHOT_INDEX_TABLE_NAME);
const CONSOLIDATION_LEDGER_TABLE: TableDefinition<u64, &[u8]> =
    TableDefinition::new(CONSOLIDATION_LEDGER_TABLE_NAME);
const CONSOLIDATION_CHECKSUM_TABLE: TableDefinition<u64, &[u8]> =
    TableDefinition::new(CONSOLIDATION_CHECKSUM_TABLE_NAME);

const ACTIVE_SNAPSHOT_KEY: &str = "__active_snapshot__";
const CHECKSUM_KEY_PREFIX: &str = "blake3:";
const METADATA_KEY_PREFIX: &str = "meta:";

const PAYLOAD_MAGIC: &[u8; 4] = b"AZCG";
const PAYLOAD_FORMAT_VERSION: u32 = 2;

/// Errors returned by `SnapshotStore`, `ProvenanceLedger`, and `RollbackManager`.
#[derive(Debug, Error)]
pub enum PersistenceError {
    #[error("redb database error: {0}")]
    Database(Box<redb::DatabaseError>),
    #[error("redb transaction error: {0}")]
    Transaction(Box<redb::TransactionError>),
    #[error("redb table error: {0}")]
    Table(#[from] redb::TableError),
    #[error("redb storage error: {0}")]
    Storage(#[from] redb::StorageError),
    #[error("redb commit error: {0}")]
    Commit(#[from] redb::CommitError),
    #[error("graph validation error: {0}")]
    Graph(#[from] GraphError),
    #[error("serialization error: {0}")]
    Serialization(#[from] serde_json::Error),
    #[error("snapshot id must not be empty")]
    EmptySnapshotId,
    #[error("snapshot not found: {0}")]
    SnapshotNotFound(String),
    #[error("unknown snapshot version: {0}")]
    VersionNotFound(u64),
    #[error("provenance entry not found for version {0}")]
    ProvenanceNotFound(u64),
    #[error("consolidation receipt not found for version {0}")]
    ConsolidationNotFound(u64),
    #[error("provenance ledger chain integrity violation: {0}")]
    ChainIntegrityViolation(String),
    #[error("missing integrity checksum for snapshot '{0}' (fail-closed)")]
    MissingChecksum(String),
    #[error("corrupted integrity checksum length for snapshot '{0}': expected 32, got {1}")]
    InvalidChecksumLength(String, usize),
    #[error("BLAKE3 checksum mismatch for snapshot '{snapshot_id}' (expected {expected}, actual {actual})")]
    ChecksumMismatch {
        snapshot_id: String,
        expected: String,
        actual: String,
    },
    #[error("restored snapshot version mismatch: expected {expected}, got {actual}")]
    VersionMismatch { expected: u64, actual: u64 },
    #[error("invalid snapshot binary payload: {0}")]
    InvalidPayload(&'static str),
}

impl From<redb::DatabaseError> for PersistenceError {
    fn from(err: redb::DatabaseError) -> Self {
        Self::Database(Box::new(err))
    }
}

impl From<redb::TransactionError> for PersistenceError {
    fn from(err: redb::TransactionError) -> Self {
        Self::Transaction(Box::new(err))
    }
}

/// Metadata recorded atomically with every graph snapshot.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SnapshotMetadata {
    pub snapshot_id: String,
    pub label: String,
    pub reason: String,
    pub graph_version: u64,
    pub num_nodes: usize,
    pub num_synapses: usize,
    pub dim: usize,
    pub payload_bytes: usize,
    /// 32-byte BLAKE3 integrity digest over the exact stored binary payload.
    pub blake3_digest: Digest256,
    /// Canonical BLAKE3 state digest of the graph including traces, counters, and weights.
    #[serde(default = "zero_digest")]
    pub canonical_state_digest: Digest256,
    pub created_at_unix_ms: u64,
}

fn zero_digest() -> Digest256 {
    Digest256::new([0u8; 32])
}

/// Tamper-evident provenance entry persisted atomically for every plastic commit.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ProvenanceEntry {
    pub graph_version: u64,
    pub prev_graph_version: u64,
    pub snapshot_id: String,
    pub reason: String,
    pub receipt: VerifiedOutcomeReceipt,
    pub applied_updates: Vec<LearningUpdate>,
    pub prev_state_digest: Digest256,
    pub new_state_digest: Digest256,
    pub provenance_chain_head: Digest256,
    pub committed_at_unix_ms: u64,
}

/// Tamper-checked full replay of both plastic provenance entries and consolidation receipts.
#[derive(Debug, Clone, PartialEq)]
pub struct ReplayedProvenanceLedger {
    pub entries: Vec<ProvenanceEntry>,
    pub consolidation_receipts: Vec<ConsolidationReceipt>,
    pub latest_chain_head: Digest256,
    pub verified_receipt_count: usize,
}

/// ACID MVCC snapshot, provenance ledger, and rollback store backed by `redb` + `blake3`.
pub struct SnapshotStore {
    db: Database,
}

impl SnapshotStore {
    /// Opens or creates the `redb` snapshot store at `path` and ensures all tables exist.
    pub fn open(path: impl AsRef<Path>) -> Result<Self, PersistenceError> {
        let path_ref = path.as_ref();
        if let Some(parent) = path_ref.parent() {
            if !parent.as_os_str().is_empty() {
                let _ = std::fs::create_dir_all(parent);
            }
        }
        let db = Database::create(path_ref)?;
        let write_txn = db.begin_write()?;
        {
            let _ = write_txn.open_table(SNAPSHOTS_TABLE)?;
            let _ = write_txn.open_table(META_TABLE)?;
            let _ = write_txn.open_table(PROVENANCE_LEDGER_TABLE)?;
            let _ = write_txn.open_table(PROVENANCE_CHECKSUM_TABLE)?;
            let _ = write_txn.open_table(VERSION_SNAPSHOT_INDEX_TABLE)?;
            let _ = write_txn.open_table(CONSOLIDATION_LEDGER_TABLE)?;
            let _ = write_txn.open_table(CONSOLIDATION_CHECKSUM_TABLE)?;
        }
        write_txn.commit()?;
        Ok(Self { db })
    }

    /// Computes a 32-byte BLAKE3 digest over `bytes`.
    pub fn compute_blake3_digest(bytes: &[u8]) -> Digest256 {
        Digest256::new(*blake3::hash(bytes).as_bytes())
    }

    /// Generates a deterministic unique snapshot ID from version and current timestamp.
    pub fn generate_snapshot_id(graph_version: u64, label: &str) -> String {
        let ts = now_unix_ms();
        let clean_label: String = label
            .chars()
            .filter(|c| c.is_ascii_alphanumeric() || *c == '-' || *c == '_')
            .take(32)
            .collect();
        if clean_label.is_empty() {
            format!("snap-v{graph_version}-{ts}")
        } else {
            format!("snap-v{graph_version}-{clean_label}-{ts}")
        }
    }

    /// Persists an immutable graph snapshot and its BLAKE3 checksum atomically.
    pub fn create_snapshot(
        &self,
        snapshot_id: &str,
        label: &str,
        reason: &str,
        graph: &CognitiveGraph,
    ) -> Result<SnapshotMetadata, PersistenceError> {
        if snapshot_id.trim().is_empty() {
            return Err(PersistenceError::EmptySnapshotId);
        }
        let (payload, metadata) = prepare_snapshot_record(snapshot_id, label, reason, graph)?;
        let meta_bytes = serde_json::to_vec(&metadata)?;
        let checksum_key = format!("{CHECKSUM_KEY_PREFIX}{snapshot_id}");
        let meta_key = format!("{METADATA_KEY_PREFIX}{snapshot_id}");

        let write_txn = self.db.begin_write()?;
        {
            let mut snapshots = write_txn.open_table(SNAPSHOTS_TABLE)?;
            let mut meta = write_txn.open_table(META_TABLE)?;
            let mut version_idx = write_txn.open_table(VERSION_SNAPSHOT_INDEX_TABLE)?;
            snapshots.insert(snapshot_id, payload.as_slice())?;
            meta.insert(
                checksum_key.as_str(),
                metadata.blake3_digest.as_bytes().as_slice(),
            )?;
            meta.insert(meta_key.as_str(), meta_bytes.as_slice())?;
            meta.insert(ACTIVE_SNAPSHOT_KEY, snapshot_id.as_bytes())?;
            version_idx.insert(metadata.graph_version, snapshot_id)?;
        }
        write_txn.commit()?;
        Ok(metadata)
    }

    /// Atomically commits a verified plasticity transition:
    /// 1. Ensures `pre_graph.version()` has a rollback checkpoint stored.
    /// 2. Persists `post_graph` snapshot + checksum + version index.
    /// 3. Persists tamper-evident `ProvenanceEntry` + its BLAKE3 checksum.
    /// 4. Updates active snapshot pointer.
    pub fn commit_plastic_transition(
        &self,
        pre_graph: &CognitiveGraph,
        post_graph: &CognitiveGraph,
        receipt: &VerifiedOutcomeReceipt,
        applied_updates: &[LearningUpdate],
        reason: &str,
    ) -> Result<ProvenanceEntry, PersistenceError> {
        let pre_version = pre_graph.version();
        let post_version = post_graph.version();
        let post_snap_id = format!("snap-v{post_version}");
        let pre_snap_id = format!("snap-v{pre_version}");

        let (post_payload, post_meta) =
            prepare_snapshot_record(&post_snap_id, "plastic-commit", reason, post_graph)?;
        let post_meta_bytes = serde_json::to_vec(&post_meta)?;
        let (pre_payload, pre_meta) =
            prepare_snapshot_record(&pre_snap_id, "pre-commit-checkpoint", reason, pre_graph)?;
        let pre_meta_bytes = serde_json::to_vec(&pre_meta)?;

        let entry = ProvenanceEntry {
            graph_version: post_version,
            prev_graph_version: pre_version,
            snapshot_id: post_snap_id.clone(),
            reason: reason.to_string(),
            receipt: receipt.clone(),
            applied_updates: applied_updates.to_vec(),
            prev_state_digest: pre_meta.canonical_state_digest,
            new_state_digest: post_meta.canonical_state_digest,
            provenance_chain_head: post_graph.provenance_chain_head(),
            committed_at_unix_ms: now_unix_ms(),
        };
        let entry_bytes = serde_json::to_vec(&entry)?;
        let entry_digest = Self::compute_blake3_digest(&entry_bytes);

        let write_txn = self.db.begin_write()?;
        {
            let mut snapshots = write_txn.open_table(SNAPSHOTS_TABLE)?;
            let mut meta = write_txn.open_table(META_TABLE)?;
            let mut version_idx = write_txn.open_table(VERSION_SNAPSHOT_INDEX_TABLE)?;
            let mut ledger = write_txn.open_table(PROVENANCE_LEDGER_TABLE)?;
            let mut ledger_cs = write_txn.open_table(PROVENANCE_CHECKSUM_TABLE)?;

            // Ensure baseline / pre-update version is always rollback-addressable.
            let pre_exists = version_idx.get(pre_version)?.is_some();
            if !pre_exists {
                let pre_cs_key = format!("{CHECKSUM_KEY_PREFIX}{pre_snap_id}");
                let pre_meta_key = format!("{METADATA_KEY_PREFIX}{pre_snap_id}");
                snapshots.insert(pre_snap_id.as_str(), pre_payload.as_slice())?;
                meta.insert(
                    pre_cs_key.as_str(),
                    pre_meta.blake3_digest.as_bytes().as_slice(),
                )?;
                meta.insert(pre_meta_key.as_str(), pre_meta_bytes.as_slice())?;
                version_idx.insert(pre_version, pre_snap_id.as_str())?;
            }

            let post_cs_key = format!("{CHECKSUM_KEY_PREFIX}{post_snap_id}");
            let post_meta_key = format!("{METADATA_KEY_PREFIX}{post_snap_id}");
            snapshots.insert(post_snap_id.as_str(), post_payload.as_slice())?;
            meta.insert(
                post_cs_key.as_str(),
                post_meta.blake3_digest.as_bytes().as_slice(),
            )?;
            meta.insert(post_meta_key.as_str(), post_meta_bytes.as_slice())?;
            meta.insert(ACTIVE_SNAPSHOT_KEY, post_snap_id.as_bytes())?;
            version_idx.insert(post_version, post_snap_id.as_str())?;

            ledger.insert(post_version, entry_bytes.as_slice())?;
            ledger_cs.insert(post_version, entry_digest.as_bytes().as_slice())?;
        }
        write_txn.commit()?;
        Ok(entry)
    }

    /// Loads and BLAKE3-verifies a single provenance ledger entry by graph version.
    pub fn load_provenance_entry(&self, version: u64) -> Result<ProvenanceEntry, PersistenceError> {
        let label = format!("provenance:v{version}");
        let read_txn = self.db.begin_read()?;
        let ledger = read_txn.open_table(PROVENANCE_LEDGER_TABLE)?;
        let ledger_cs = read_txn.open_table(PROVENANCE_CHECKSUM_TABLE)?;

        let payload_guard = ledger
            .get(version)?
            .ok_or(PersistenceError::ProvenanceNotFound(version))?;
        let payload = payload_guard.value();

        let cs_guard = ledger_cs
            .get(version)?
            .ok_or_else(|| PersistenceError::MissingChecksum(label.clone()))?;
        verify_blake3_bytes(&label, payload, cs_guard.value())?;

        let entry: ProvenanceEntry = serde_json::from_slice(payload)?;
        if entry.graph_version != version {
            return Err(PersistenceError::VersionMismatch {
                expected: version,
                actual: entry.graph_version,
            });
        }
        Ok(entry)
    }

    /// Lists and integrity-verifies all provenance ledger entries in monotonic version order.
    pub fn list_provenance_entries(&self) -> Result<Vec<ProvenanceEntry>, PersistenceError> {
        let read_txn = self.db.begin_read()?;
        let ledger = read_txn.open_table(PROVENANCE_LEDGER_TABLE)?;
        let ledger_cs = read_txn.open_table(PROVENANCE_CHECKSUM_TABLE)?;

        let mut out = Vec::new();
        for item in ledger.iter()? {
            let (ver_guard, val_guard) = item?;
            let version = ver_guard.value();
            let payload = val_guard.value();
            let label = format!("provenance:v{version}");
            let cs_guard = ledger_cs
                .get(version)?
                .ok_or_else(|| PersistenceError::MissingChecksum(label.clone()))?;
            verify_blake3_bytes(&label, payload, cs_guard.value())?;
            let entry: ProvenanceEntry = serde_json::from_slice(payload)?;
            if entry.graph_version != version {
                return Err(PersistenceError::VersionMismatch {
                    expected: version,
                    actual: entry.graph_version,
                });
            }
            out.push(entry);
        }
        out.sort_by_key(|e| e.graph_version);
        Ok(out)
    }

    /// Atomically persists a promoted consolidation snapshot and its tamper-evident
    /// `ConsolidationReceipt` inside a single `redb` write transaction.
    pub fn commit_consolidation_transition(
        &self,
        pre_graph: &CognitiveGraph,
        post_graph: &CognitiveGraph,
        receipt: &ConsolidationReceipt,
    ) -> Result<ConsolidationReceipt, PersistenceError> {
        receipt
            .validate()
            .map_err(|e| PersistenceError::ChainIntegrityViolation(e.to_string()))?;

        let pre_version = pre_graph.version();
        let post_version = post_graph.version();
        if receipt.version_before != pre_version || receipt.version_after != post_version {
            return Err(PersistenceError::VersionMismatch {
                expected: post_version,
                actual: receipt.version_after,
            });
        }
        let pre_snap_id = format!("snap-v{pre_version}");
        let post_snap_id = format!("snap-v{post_version}");

        let (pre_payload, pre_meta) = prepare_snapshot_record(
            &pre_snap_id,
            "pre-consolidation-checkpoint",
            &receipt.reason,
            pre_graph,
        )?;
        let pre_meta_bytes = serde_json::to_vec(&pre_meta)?;
        let (post_payload, post_meta) = prepare_snapshot_record(
            &post_snap_id,
            "consolidation-commit",
            &receipt.reason,
            post_graph,
        )?;
        let post_meta_bytes = serde_json::to_vec(&post_meta)?;

        let receipt_bytes = serde_json::to_vec(receipt)?;
        let receipt_digest = Self::compute_blake3_digest(&receipt_bytes);

        let write_txn = self.db.begin_write()?;
        {
            let mut snapshots = write_txn.open_table(SNAPSHOTS_TABLE)?;
            let mut meta = write_txn.open_table(META_TABLE)?;
            let mut version_idx = write_txn.open_table(VERSION_SNAPSHOT_INDEX_TABLE)?;
            let mut cons_ledger = write_txn.open_table(CONSOLIDATION_LEDGER_TABLE)?;
            let mut cons_cs = write_txn.open_table(CONSOLIDATION_CHECKSUM_TABLE)?;

            if version_idx.get(pre_version)?.is_none() {
                let pre_cs_key = format!("{CHECKSUM_KEY_PREFIX}{pre_snap_id}");
                let pre_meta_key = format!("{METADATA_KEY_PREFIX}{pre_snap_id}");
                snapshots.insert(pre_snap_id.as_str(), pre_payload.as_slice())?;
                meta.insert(
                    pre_cs_key.as_str(),
                    pre_meta.blake3_digest.as_bytes().as_slice(),
                )?;
                meta.insert(pre_meta_key.as_str(), pre_meta_bytes.as_slice())?;
                version_idx.insert(pre_version, pre_snap_id.as_str())?;
            }

            let post_cs_key = format!("{CHECKSUM_KEY_PREFIX}{post_snap_id}");
            let post_meta_key = format!("{METADATA_KEY_PREFIX}{post_snap_id}");
            snapshots.insert(post_snap_id.as_str(), post_payload.as_slice())?;
            meta.insert(
                post_cs_key.as_str(),
                post_meta.blake3_digest.as_bytes().as_slice(),
            )?;
            meta.insert(post_meta_key.as_str(), post_meta_bytes.as_slice())?;
            meta.insert(ACTIVE_SNAPSHOT_KEY, post_snap_id.as_bytes())?;
            version_idx.insert(post_version, post_snap_id.as_str())?;

            cons_ledger.insert(post_version, receipt_bytes.as_slice())?;
            cons_cs.insert(post_version, receipt_digest.as_bytes().as_slice())?;
        }
        write_txn.commit()?;
        Ok(receipt.clone())
    }

    /// Loads and BLAKE3-verifies a single `ConsolidationReceipt` by `version_after`.
    pub fn load_consolidation_receipt(
        &self,
        version: u64,
    ) -> Result<ConsolidationReceipt, PersistenceError> {
        let label = format!("consolidation:v{version}");
        let read_txn = self.db.begin_read()?;
        let cons_ledger = read_txn.open_table(CONSOLIDATION_LEDGER_TABLE)?;
        let cons_cs = read_txn.open_table(CONSOLIDATION_CHECKSUM_TABLE)?;

        let payload_guard = cons_ledger
            .get(version)?
            .ok_or(PersistenceError::ConsolidationNotFound(version))?;
        let payload = payload_guard.value();

        let cs_guard = cons_cs
            .get(version)?
            .ok_or_else(|| PersistenceError::MissingChecksum(label.clone()))?;
        verify_blake3_bytes(&label, payload, cs_guard.value())?;

        let receipt: ConsolidationReceipt = serde_json::from_slice(payload)?;
        if receipt.version_after != version {
            return Err(PersistenceError::VersionMismatch {
                expected: version,
                actual: receipt.version_after,
            });
        }
        receipt.validate().map_err(|e| {
            PersistenceError::ChainIntegrityViolation(format!(
                "invalid consolidation receipt v{version}: {e}"
            ))
        })?;
        Ok(receipt)
    }

    /// Lists and BLAKE3-verifies all persisted `ConsolidationReceipt` records.
    pub fn list_consolidation_receipts(
        &self,
    ) -> Result<Vec<ConsolidationReceipt>, PersistenceError> {
        let read_txn = self.db.begin_read()?;
        let cons_ledger = read_txn.open_table(CONSOLIDATION_LEDGER_TABLE)?;
        let cons_cs = read_txn.open_table(CONSOLIDATION_CHECKSUM_TABLE)?;

        let mut out = Vec::new();
        for item in cons_ledger.iter()? {
            let (ver_guard, val_guard) = item?;
            let version = ver_guard.value();
            let payload = val_guard.value();
            let label = format!("consolidation:v{version}");
            let cs_guard = cons_cs
                .get(version)?
                .ok_or_else(|| PersistenceError::MissingChecksum(label.clone()))?;
            verify_blake3_bytes(&label, payload, cs_guard.value())?;
            let receipt: ConsolidationReceipt = serde_json::from_slice(payload)?;
            if receipt.version_after != version {
                return Err(PersistenceError::VersionMismatch {
                    expected: version,
                    actual: receipt.version_after,
                });
            }
            receipt.validate().map_err(|e| {
                PersistenceError::ChainIntegrityViolation(format!(
                    "invalid consolidation receipt v{version}: {e}"
                ))
            })?;
            out.push(receipt);
        }
        out.sort_by_key(|r| r.version_after);
        Ok(out)
    }

    /// Performs a full tamper-checked replay of the entire `ProvenanceLedger` chain
    /// (both `VerifiedOutcomeReceipt` entries and `ConsolidationReceipt` entries).
    /// Fails closed immediately if any record is tampered, missing a checksum, has an
    /// invalid receipt, or violates contiguous digest/version chaining.
    pub fn verify_and_replay_provenance_ledger(
        &self,
    ) -> Result<ReplayedProvenanceLedger, PersistenceError> {
        let read_txn = self.db.begin_read()?;
        let ledger = read_txn.open_table(PROVENANCE_LEDGER_TABLE)?;
        let ledger_cs = read_txn.open_table(PROVENANCE_CHECKSUM_TABLE)?;
        let cons_ledger = read_txn.open_table(CONSOLIDATION_LEDGER_TABLE)?;
        let cons_cs = read_txn.open_table(CONSOLIDATION_CHECKSUM_TABLE)?;

        let mut entries = Vec::new();
        for item in ledger.iter()? {
            let (ver_guard, val_guard) = item?;
            let version = ver_guard.value();
            let payload = val_guard.value();
            let label = format!("provenance:v{version}");
            let cs_guard = ledger_cs
                .get(version)?
                .ok_or_else(|| PersistenceError::MissingChecksum(label.clone()))?;
            verify_blake3_bytes(&label, payload, cs_guard.value())?;
            let entry: ProvenanceEntry = serde_json::from_slice(payload)?;
            if entry.graph_version != version {
                return Err(PersistenceError::VersionMismatch {
                    expected: version,
                    actual: entry.graph_version,
                });
            }
            entry.receipt.validate().map_err(|e| {
                PersistenceError::ChainIntegrityViolation(format!(
                    "invalid receipt v{version}: {e}"
                ))
            })?;
            if entry.receipt.evidence_sha256.as_bytes() == &[0u8; 32] {
                return Err(PersistenceError::ChainIntegrityViolation(format!(
                    "zero evidence digest at v{version}"
                )));
            }
            if entry.prev_graph_version >= entry.graph_version {
                return Err(PersistenceError::ChainIntegrityViolation(format!(
                    "non-monotonic version transition {} -> {}",
                    entry.prev_graph_version, entry.graph_version
                )));
            }
            entries.push(entry);
        }
        entries.sort_by_key(|e| e.graph_version);

        let mut consolidation_receipts = Vec::new();
        for item in cons_ledger.iter()? {
            let (ver_guard, val_guard) = item?;
            let version = ver_guard.value();
            let payload = val_guard.value();
            let label = format!("consolidation:v{version}");
            let cs_guard = cons_cs
                .get(version)?
                .ok_or_else(|| PersistenceError::MissingChecksum(label.clone()))?;
            verify_blake3_bytes(&label, payload, cs_guard.value())?;
            let receipt: ConsolidationReceipt = serde_json::from_slice(payload)?;
            if receipt.version_after != version {
                return Err(PersistenceError::VersionMismatch {
                    expected: version,
                    actual: receipt.version_after,
                });
            }
            receipt.validate().map_err(|e| {
                PersistenceError::ChainIntegrityViolation(format!(
                    "invalid consolidation receipt v{version}: {e}"
                ))
            })?;
            consolidation_receipts.push(receipt);
        }
        consolidation_receipts.sort_by_key(|r| r.version_after);

        // Verify chained state digests across contiguous interleaved records.
        enum ChainItem<'a> {
            Plastic(&'a ProvenanceEntry),
            Consolidation(&'a ConsolidationReceipt),
        }
        let mut combined: Vec<(u64, ChainItem<'_>)> =
            Vec::with_capacity(entries.len() + consolidation_receipts.len());
        for e in &entries {
            combined.push((e.graph_version, ChainItem::Plastic(e)));
        }
        for r in &consolidation_receipts {
            combined.push((r.version_after, ChainItem::Consolidation(r)));
        }
        combined.sort_by_key(|(v, _)| *v);

        let mut last_state: Option<(u64, Digest256)> = None;
        let mut latest_chain_head = Digest256::new([0u8; 32]);
        for (ver, item) in combined {
            let (prev_ver, prev_digest, new_digest, chain_head) = match item {
                ChainItem::Plastic(e) => (
                    e.prev_graph_version,
                    e.prev_state_digest,
                    e.new_state_digest,
                    e.provenance_chain_head,
                ),
                ChainItem::Consolidation(r) => (
                    r.version_before,
                    r.pre_state_digest,
                    r.post_state_digest,
                    r.provenance_chain_head,
                ),
            };
            if prev_ver.saturating_add(1) != ver {
                return Err(PersistenceError::ChainIntegrityViolation(format!(
                    "non-unit version step in ledger: v{prev_ver} -> v{ver}"
                )));
            }
            if chain_head.as_bytes() == &[0u8; 32] {
                return Err(PersistenceError::ChainIntegrityViolation(format!(
                    "zero provenance_chain_head at v{ver}"
                )));
            }
            if let Some((last_ver, last_digest)) = last_state {
                let expected_ver = last_ver.saturating_add(1);
                if ver != expected_ver || prev_ver != last_ver {
                    return Err(PersistenceError::ChainIntegrityViolation(format!(
                        "missing or discontinuous ledger version after v{last_ver}: found v{prev_ver} -> v{ver} (expected v{expected_ver})"
                    )));
                }
                if prev_digest != last_digest {
                    return Err(PersistenceError::ChainIntegrityViolation(format!(
                        "state digest break between v{last_ver} and v{ver}"
                    )));
                }
            }
            last_state = Some((ver, new_digest));
            latest_chain_head = chain_head;
        }

        let verified_receipt_count = entries.len();
        Ok(ReplayedProvenanceLedger {
            entries,
            consolidation_receipts,
            latest_chain_head,
            verified_receipt_count,
        })
    }

    /// Verifies the stored BLAKE3 checksum and returns the reconstructed `CognitiveGraph`
    /// and its metadata. Fails closed on any missing or mismatched checksum.
    pub fn load_snapshot(
        &self,
        snapshot_id: &str,
    ) -> Result<(CognitiveGraph, SnapshotMetadata), PersistenceError> {
        if snapshot_id.trim().is_empty() {
            return Err(PersistenceError::EmptySnapshotId);
        }
        let checksum_key = format!("{CHECKSUM_KEY_PREFIX}{snapshot_id}");
        let meta_key = format!("{METADATA_KEY_PREFIX}{snapshot_id}");

        let read_txn = self.db.begin_read()?;
        let snapshots = read_txn.open_table(SNAPSHOTS_TABLE)?;
        let meta = read_txn.open_table(META_TABLE)?;

        let payload_guard = snapshots
            .get(snapshot_id)?
            .ok_or_else(|| PersistenceError::SnapshotNotFound(snapshot_id.to_string()))?;
        let payload = payload_guard.value();

        let checksum_guard = meta
            .get(checksum_key.as_str())?
            .ok_or_else(|| PersistenceError::MissingChecksum(snapshot_id.to_string()))?;
        let actual_hash = verify_blake3_bytes(snapshot_id, payload, checksum_guard.value())?;

        let meta_guard = meta
            .get(meta_key.as_str())?
            .ok_or_else(|| PersistenceError::SnapshotNotFound(snapshot_id.to_string()))?;
        let metadata: SnapshotMetadata = serde_json::from_slice(meta_guard.value())?;
        if metadata.blake3_digest.as_bytes() != actual_hash.as_bytes() {
            return Err(PersistenceError::ChecksumMismatch {
                snapshot_id: snapshot_id.to_string(),
                expected: metadata.blake3_digest.to_hex(),
                actual: actual_hash.to_hex().to_string(),
            });
        }

        let decoded = decode_snapshot_binary(payload)?;
        let graph = CognitiveGraph::from_snapshot_data(decoded)?;
        Ok((graph, metadata))
    }

    /// Atomically verifies integrity, restores `snapshot_id` into `shared_graph` via
    /// wait-free `arc-swap`, and records the active snapshot pointer in `redb`.
    pub fn rollback_snapshot(
        &self,
        snapshot_id: &str,
        shared_graph: &SharedGraph,
        _reason: &str,
    ) -> Result<SnapshotMetadata, PersistenceError> {
        let (graph, metadata) = self.load_snapshot(snapshot_id)?;
        let write_txn = self.db.begin_write()?;
        {
            let mut meta = write_txn.open_table(META_TABLE)?;
            meta.insert(ACTIVE_SNAPSHOT_KEY, snapshot_id.as_bytes())?;
        }
        write_txn.commit()?;
        shared_graph.swap(graph);
        Ok(metadata)
    }

    /// Rolls back `shared_graph` to the exact stored snapshot for `target_version`,
    /// verifying both BLAKE3 payload integrity and version equality (fail-closed).
    pub fn rollback_to_version(
        &self,
        target_version: u64,
        shared_graph: &SharedGraph,
        reason: &str,
    ) -> Result<SnapshotMetadata, PersistenceError> {
        let snapshot_id = {
            let read_txn = self.db.begin_read()?;
            let version_idx = read_txn.open_table(VERSION_SNAPSHOT_INDEX_TABLE)?;
            let guard = version_idx
                .get(target_version)?
                .ok_or(PersistenceError::VersionNotFound(target_version))?;
            guard.value().to_string()
        };
        let (graph, metadata) = self.load_snapshot(&snapshot_id)?;
        if graph.version() != target_version {
            return Err(PersistenceError::VersionMismatch {
                expected: target_version,
                actual: graph.version(),
            });
        }
        let _ = reason;
        let write_txn = self.db.begin_write()?;
        {
            let mut meta = write_txn.open_table(META_TABLE)?;
            meta.insert(ACTIVE_SNAPSHOT_KEY, snapshot_id.as_bytes())?;
        }
        write_txn.commit()?;
        shared_graph.swap(graph);
        Ok(metadata)
    }

    /// Checks snapshot payload integrity against its stored BLAKE3 checksum.
    pub fn verify_snapshot_integrity(&self, snapshot_id: &str) -> Result<bool, PersistenceError> {
        let _ = self.load_snapshot(snapshot_id)?;
        Ok(true)
    }

    /// Returns the currently active snapshot ID, if any.
    pub fn active_snapshot_id(&self) -> Result<Option<String>, PersistenceError> {
        let read_txn = self.db.begin_read()?;
        let meta = read_txn.open_table(META_TABLE)?;
        let Some(guard) = meta.get(ACTIVE_SNAPSHOT_KEY)? else {
            return Ok(None);
        };
        let id = std::str::from_utf8(guard.value())
            .map_err(|_| PersistenceError::InvalidPayload("non-utf8 active snapshot id"))?;
        Ok(Some(id.to_string()))
    }

    /// Lists metadata for all stored snapshots in deterministic snapshot ID order.
    pub fn list_snapshots(&self) -> Result<Vec<SnapshotMetadata>, PersistenceError> {
        let read_txn = self.db.begin_read()?;
        let meta = read_txn.open_table(META_TABLE)?;
        let mut out = Vec::new();
        for item in meta.iter()? {
            let (key, val) = item?;
            if key.value().starts_with(METADATA_KEY_PREFIX) {
                let record: SnapshotMetadata = serde_json::from_slice(val.value())?;
                out.push(record);
            }
        }
        out.sort_by(|a, b| a.snapshot_id.cmp(&b.snapshot_id));
        Ok(out)
    }
}

/// Domain handle exposing versioned provenance ledger operations over `SnapshotStore`.
#[derive(Clone)]
pub struct ProvenanceLedger {
    store: Arc<SnapshotStore>,
}

impl ProvenanceLedger {
    pub fn new(store: Arc<SnapshotStore>) -> Self {
        Self { store }
    }

    pub fn load(&self, version: u64) -> Result<ProvenanceEntry, PersistenceError> {
        self.store.load_provenance_entry(version)
    }

    pub fn list_all(&self) -> Result<Vec<ProvenanceEntry>, PersistenceError> {
        self.store.list_provenance_entries()
    }

    pub fn replay_verified(&self) -> Result<ReplayedProvenanceLedger, PersistenceError> {
        self.store.verify_and_replay_provenance_ledger()
    }

    pub fn load_consolidation(
        &self,
        version: u64,
    ) -> Result<ConsolidationReceipt, PersistenceError> {
        self.store.load_consolidation_receipt(version)
    }

    pub fn list_consolidations(&self) -> Result<Vec<ConsolidationReceipt>, PersistenceError> {
        self.store.list_consolidation_receipts()
    }
}

/// Domain handle exposing bit-exact version and snapshot rollback over `SnapshotStore`.
#[derive(Clone)]
pub struct RollbackManager {
    store: Arc<SnapshotStore>,
}

impl RollbackManager {
    pub fn new(store: Arc<SnapshotStore>) -> Self {
        Self { store }
    }

    pub fn rollback_to_version(
        &self,
        target_version: u64,
        shared_graph: &SharedGraph,
        reason: &str,
    ) -> Result<SnapshotMetadata, PersistenceError> {
        self.store
            .rollback_to_version(target_version, shared_graph, reason)
    }

    pub fn rollback_snapshot(
        &self,
        snapshot_id: &str,
        shared_graph: &SharedGraph,
        reason: &str,
    ) -> Result<SnapshotMetadata, PersistenceError> {
        self.store
            .rollback_snapshot(snapshot_id, shared_graph, reason)
    }
}

fn prepare_snapshot_record(
    snapshot_id: &str,
    label: &str,
    reason: &str,
    graph: &CognitiveGraph,
) -> Result<(Vec<u8>, SnapshotMetadata), PersistenceError> {
    let data = graph.to_snapshot_data();
    let payload = encode_snapshot_binary(&data)?;
    let digest = SnapshotStore::compute_blake3_digest(&payload);
    let canonical_state_digest = graph.compute_canonical_digest();
    let metadata = SnapshotMetadata {
        snapshot_id: snapshot_id.to_string(),
        label: label.to_string(),
        reason: reason.to_string(),
        graph_version: data.version,
        num_nodes: data.node_ids.len(),
        num_synapses: data.synapses.len(),
        dim: data.dim,
        payload_bytes: payload.len(),
        blake3_digest: digest,
        canonical_state_digest,
        created_at_unix_ms: now_unix_ms(),
    };
    Ok((payload, metadata))
}

fn verify_blake3_bytes(
    label: &str,
    payload: &[u8],
    expected_bytes: &[u8],
) -> Result<blake3::Hash, PersistenceError> {
    if expected_bytes.len() != 32 {
        return Err(PersistenceError::InvalidChecksumLength(
            label.to_string(),
            expected_bytes.len(),
        ));
    }
    let mut expected_arr = [0u8; 32];
    expected_arr.copy_from_slice(expected_bytes);
    let expected_hash = blake3::Hash::from_bytes(expected_arr);
    let actual_hash = blake3::hash(payload);
    if expected_hash != actual_hash {
        return Err(PersistenceError::ChecksumMismatch {
            snapshot_id: label.to_string(),
            expected: expected_hash.to_hex().to_string(),
            actual: actual_hash.to_hex().to_string(),
        });
    }
    Ok(actual_hash)
}

fn now_unix_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

/// Deterministic little-endian binary encoder for `GraphSnapshotData` (format v2).
fn encode_snapshot_binary(data: &GraphSnapshotData) -> Result<Vec<u8>, PersistenceError> {
    let mut buf = Vec::with_capacity(
        128 + data.node_states.len() * 4 + data.synapses.len() * 112 + data.node_ids.len() * 16,
    );
    buf.extend_from_slice(PAYLOAD_MAGIC);
    buf.extend_from_slice(&PAYLOAD_FORMAT_VERSION.to_le_bytes());
    buf.extend_from_slice(&data.version.to_le_bytes());
    buf.extend_from_slice(&(data.dim as u32).to_le_bytes());
    buf.push(u8::from(data.frozen));
    buf.extend_from_slice(&(data.node_ids.len() as u32).to_le_bytes());
    buf.extend_from_slice(&(data.synapses.len() as u32).to_le_bytes());
    buf.extend_from_slice(data.provenance_chain_head.as_bytes());

    for &id in &data.node_ids {
        buf.extend_from_slice(&id.0.to_le_bytes());
    }
    for &kind in &data.node_kinds {
        buf.push(encode_node_kind(kind));
    }
    for &theta in &data.node_thresholds {
        buf.extend_from_slice(&theta.to_le_bytes());
    }
    for &state in &data.node_states {
        buf.extend_from_slice(&state.to_le_bytes());
    }
    for &act in &data.last_node_activations {
        buf.extend_from_slice(&act.to_le_bytes());
    }
    for label in &data.node_labels {
        let bytes = label.as_bytes();
        let len: u32 = bytes
            .len()
            .try_into()
            .map_err(|_| PersistenceError::InvalidPayload("label too long"))?;
        buf.extend_from_slice(&len.to_le_bytes());
        buf.extend_from_slice(bytes);
    }
    for syn in &data.synapses {
        buf.extend_from_slice(&syn.id.0.to_le_bytes());
        buf.extend_from_slice(&syn.source.0.to_le_bytes());
        buf.extend_from_slice(&syn.target.0.to_le_bytes());
        buf.push(encode_domain(syn.domain));
        buf.push(encode_synapse_kind(syn.kind));
        buf.push(encode_eligibility(syn.eligibility));
        buf.extend_from_slice(&syn.weight.to_le_bytes());
        buf.extend_from_slice(&syn.w_min.to_le_bytes());
        buf.extend_from_slice(&syn.w_max.to_le_bytes());
        buf.extend_from_slice(&syn.confidence.to_le_bytes());
        buf.extend_from_slice(&syn.version.to_le_bytes());
    }
    for &c in &data.syn_activation_counts {
        buf.extend_from_slice(&c.to_le_bytes());
    }
    for &c in &data.syn_success_counts {
        buf.extend_from_slice(&c.to_le_bytes());
    }
    for &c in &data.syn_failure_counts {
        buf.extend_from_slice(&c.to_le_bytes());
    }
    for &z in &data.syn_eligibility_traces {
        buf.extend_from_slice(&z.to_le_bytes());
    }
    for p in &data.syn_provenance_hashes {
        buf.extend_from_slice(p.as_bytes());
    }
    Ok(buf)
}

struct Cursor<'a> {
    bytes: &'a [u8],
    pos: usize,
}

impl<'a> Cursor<'a> {
    fn new(bytes: &'a [u8]) -> Self {
        Self { bytes, pos: 0 }
    }

    fn take(&mut self, n: usize) -> Result<&'a [u8], PersistenceError> {
        let end = self
            .pos
            .checked_add(n)
            .ok_or(PersistenceError::InvalidPayload("cursor overflow"))?;
        if end > self.bytes.len() {
            return Err(PersistenceError::InvalidPayload("unexpected EOF"));
        }
        let slice = &self.bytes[self.pos..end];
        self.pos = end;
        Ok(slice)
    }

    fn read_u8(&mut self) -> Result<u8, PersistenceError> {
        Ok(self.take(1)?[0])
    }

    fn read_u32(&mut self) -> Result<u32, PersistenceError> {
        let s = self.take(4)?;
        Ok(u32::from_le_bytes([s[0], s[1], s[2], s[3]]))
    }

    fn read_u64(&mut self) -> Result<u64, PersistenceError> {
        let s = self.take(8)?;
        Ok(u64::from_le_bytes([
            s[0], s[1], s[2], s[3], s[4], s[5], s[6], s[7],
        ]))
    }

    fn read_f32(&mut self) -> Result<f32, PersistenceError> {
        Ok(f32::from_bits(self.read_u32()?))
    }

    fn read_digest256(&mut self) -> Result<Digest256, PersistenceError> {
        let s = self.take(32)?;
        let mut arr = [0u8; 32];
        arr.copy_from_slice(s);
        Ok(Digest256::new(arr))
    }
}

fn decode_snapshot_binary(bytes: &[u8]) -> Result<GraphSnapshotData, PersistenceError> {
    let mut cur = Cursor::new(bytes);
    if cur.take(4)? != PAYLOAD_MAGIC {
        return Err(PersistenceError::InvalidPayload("bad magic header"));
    }
    let fmt_ver = cur.read_u32()?;
    if fmt_ver != PAYLOAD_FORMAT_VERSION {
        return Err(PersistenceError::InvalidPayload(
            "unsupported format version",
        ));
    }
    let version = cur.read_u64()?;
    let dim = cur.read_u32()? as usize;
    let frozen_byte = cur.read_u8()?;
    if frozen_byte > 1 {
        return Err(PersistenceError::InvalidPayload("invalid frozen flag"));
    }
    let frozen = frozen_byte == 1;
    let num_nodes = cur.read_u32()? as usize;
    let num_synapses = cur.read_u32()? as usize;
    let provenance_chain_head = cur.read_digest256()?;

    let mut node_ids = Vec::with_capacity(num_nodes);
    for _ in 0..num_nodes {
        node_ids.push(NodeId(cur.read_u32()?));
    }
    let mut node_kinds = Vec::with_capacity(num_nodes);
    for _ in 0..num_nodes {
        node_kinds.push(decode_node_kind(cur.read_u8()?)?);
    }
    let mut node_thresholds = Vec::with_capacity(num_nodes);
    for _ in 0..num_nodes {
        node_thresholds.push(cur.read_f32()?);
    }
    let total_states = num_nodes
        .checked_mul(dim)
        .ok_or(PersistenceError::InvalidPayload("state length overflow"))?;
    let mut node_states = Vec::with_capacity(total_states);
    for _ in 0..total_states {
        node_states.push(cur.read_f32()?);
    }
    let mut last_node_activations = Vec::with_capacity(num_nodes);
    for _ in 0..num_nodes {
        last_node_activations.push(cur.read_f32()?);
    }
    let mut node_labels = Vec::with_capacity(num_nodes);
    for _ in 0..num_nodes {
        let len = cur.read_u32()? as usize;
        let raw = cur.take(len)?;
        let label = std::str::from_utf8(raw)
            .map_err(|_| PersistenceError::InvalidPayload("non-utf8 node label"))?;
        node_labels.push(label.to_string());
    }
    let mut synapses = Vec::with_capacity(num_synapses);
    for _ in 0..num_synapses {
        let id = SynapseId(cur.read_u32()?);
        let source = NodeId(cur.read_u32()?);
        let target = NodeId(cur.read_u32()?);
        let domain = decode_domain(cur.read_u8()?)?;
        let kind = decode_synapse_kind(cur.read_u8()?)?;
        let eligibility = decode_eligibility(cur.read_u8()?)?;
        let weight = cur.read_f32()?;
        let w_min = cur.read_f32()?;
        let w_max = cur.read_f32()?;
        let confidence = cur.read_f32()?;
        let syn_ver = cur.read_u64()?;
        synapses.push(Synapse {
            id,
            source,
            target,
            domain,
            kind,
            weight,
            w_min,
            w_max,
            confidence,
            eligibility,
            version: syn_ver,
        });
    }
    let mut syn_activation_counts = Vec::with_capacity(num_synapses);
    for _ in 0..num_synapses {
        syn_activation_counts.push(cur.read_u64()?);
    }
    let mut syn_success_counts = Vec::with_capacity(num_synapses);
    for _ in 0..num_synapses {
        syn_success_counts.push(cur.read_u64()?);
    }
    let mut syn_failure_counts = Vec::with_capacity(num_synapses);
    for _ in 0..num_synapses {
        syn_failure_counts.push(cur.read_u64()?);
    }
    let mut syn_eligibility_traces = Vec::with_capacity(num_synapses);
    for _ in 0..num_synapses {
        syn_eligibility_traces.push(cur.read_f32()?);
    }
    let mut syn_provenance_hashes = Vec::with_capacity(num_synapses);
    for _ in 0..num_synapses {
        syn_provenance_hashes.push(cur.read_digest256()?);
    }
    if cur.pos != bytes.len() {
        return Err(PersistenceError::InvalidPayload(
            "trailing bytes in payload",
        ));
    }

    Ok(GraphSnapshotData {
        version,
        dim,
        node_ids,
        node_kinds,
        node_thresholds,
        node_states,
        node_labels,
        synapses,
        frozen,
        syn_activation_counts,
        syn_success_counts,
        syn_failure_counts,
        syn_eligibility_traces,
        syn_provenance_hashes,
        last_node_activations,
        provenance_chain_head,
    })
}

const fn encode_domain(d: GraphDomain) -> u8 {
    match d {
        GraphDomain::KnowledgeGraphRef => 1,
        GraphDomain::CognitiveGraph => 2,
        GraphDomain::WorkflowGraphRef => 3,
    }
}

fn decode_domain(v: u8) -> Result<GraphDomain, PersistenceError> {
    match v {
        1 => Ok(GraphDomain::KnowledgeGraphRef),
        2 => Ok(GraphDomain::CognitiveGraph),
        3 => Ok(GraphDomain::WorkflowGraphRef),
        _ => Err(PersistenceError::InvalidPayload("unknown GraphDomain tag")),
    }
}

const fn encode_node_kind(k: NodeKind) -> u8 {
    match k {
        NodeKind::Perception => 1,
        NodeKind::Classifier => 2,
        NodeKind::Planner => 3,
        NodeKind::Reasoner => 4,
        NodeKind::MemoryReader => 5,
        NodeKind::MemoryAdvisor => 6,
        NodeKind::Retriever => 7,
        NodeKind::Verifier => 8,
        NodeKind::Critic => 9,
        NodeKind::Synthesizer => 10,
        NodeKind::Router => 11,
        NodeKind::Coordinator => 12,
    }
}

fn decode_node_kind(v: u8) -> Result<NodeKind, PersistenceError> {
    match v {
        1 => Ok(NodeKind::Perception),
        2 => Ok(NodeKind::Classifier),
        3 => Ok(NodeKind::Planner),
        4 => Ok(NodeKind::Reasoner),
        5 => Ok(NodeKind::MemoryReader),
        6 => Ok(NodeKind::MemoryAdvisor),
        7 => Ok(NodeKind::Retriever),
        8 => Ok(NodeKind::Verifier),
        9 => Ok(NodeKind::Critic),
        10 => Ok(NodeKind::Synthesizer),
        11 => Ok(NodeKind::Router),
        12 => Ok(NodeKind::Coordinator),
        _ => Err(PersistenceError::InvalidPayload("unknown NodeKind tag")),
    }
}

const fn encode_synapse_kind(k: SynapseKind) -> u8 {
    match k {
        SynapseKind::Dependency => 1,
        SynapseKind::DataFlow => 2,
        SynapseKind::Activation => 3,
        SynapseKind::LearnedAssociation => 4,
        SynapseKind::MemoryAssociation => 5,
        SynapseKind::Delegation => 6,
        SynapseKind::Feedback => 7,
    }
}

fn decode_synapse_kind(v: u8) -> Result<SynapseKind, PersistenceError> {
    match v {
        1 => Ok(SynapseKind::Dependency),
        2 => Ok(SynapseKind::DataFlow),
        3 => Ok(SynapseKind::Activation),
        4 => Ok(SynapseKind::LearnedAssociation),
        5 => Ok(SynapseKind::MemoryAssociation),
        6 => Ok(SynapseKind::Delegation),
        7 => Ok(SynapseKind::Feedback),
        _ => Err(PersistenceError::InvalidPayload("unknown SynapseKind tag")),
    }
}

const fn encode_eligibility(e: LearningEligibility) -> u8 {
    match e {
        LearningEligibility::Frozen => 1,
        LearningEligibility::SessionWorkingMemoryOnly => 2,
        LearningEligibility::VerifiedThreeFactorPlastic => 3,
    }
}

fn decode_eligibility(v: u8) -> Result<LearningEligibility, PersistenceError> {
    match v {
        1 => Ok(LearningEligibility::Frozen),
        2 => Ok(LearningEligibility::SessionWorkingMemoryOnly),
        3 => Ok(LearningEligibility::VerifiedThreeFactorPlastic),
        _ => Err(PersistenceError::InvalidPayload(
            "unknown LearningEligibility tag",
        )),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use azark_cog_graph::{
        accumulate_eligibility_traces, build_synthetic_graph, NodeSpec, PlasticityConfig,
        SynapseEngine,
    };
    use azark_cog_types::SessionId;
    use tempfile::tempdir;

    #[test]
    fn create_load_and_rollback_round_trip_bit_exact() {
        let dir = tempdir().expect("tempdir");
        let db_path = dir.path().join("snapshots.redb");
        let store = SnapshotStore::open(&db_path).expect("open store");

        let g1 = build_synthetic_graph(16, 32, 32, 42).expect("g1");
        let mut g2_data = g1.to_snapshot_data();
        g2_data.version = 2;
        g2_data.node_states[0] = 0.777;
        let g2 = CognitiveGraph::from_snapshot_data(g2_data).expect("g2");

        let meta1 = store
            .create_snapshot("snap-1", "baseline", "initial", &g1)
            .expect("create snap-1");
        assert_eq!(meta1.graph_version, 1);
        assert!(store.verify_snapshot_integrity("snap-1").expect("verify"));

        let shared = SharedGraph::new(g2);
        assert_eq!(shared.current_version(), 2);

        let restored_meta = store
            .rollback_snapshot("snap-1", &shared, "test rollback")
            .expect("rollback");
        assert_eq!(restored_meta.snapshot_id, "snap-1");
        assert_eq!(shared.current_version(), 1);
        assert_eq!(shared.load().node_states(), g1.node_states());
        assert_eq!(
            store.active_snapshot_id().expect("active id"),
            Some("snap-1".to_string())
        );

        let listed = store.list_snapshots().expect("list");
        assert_eq!(listed.len(), 1);
    }

    #[test]
    fn bit_flip_in_payload_fails_closed() {
        let dir = tempdir().expect("tempdir");
        let db_path = dir.path().join("tamper.redb");
        let store = SnapshotStore::open(&db_path).expect("open store");
        let graph = build_synthetic_graph(8, 16, 16, 7).expect("graph");

        store
            .create_snapshot("snap-ok", "clean", "test", &graph)
            .expect("create");
        drop(store);

        {
            let raw_db = Database::create(&db_path).expect("reopen raw db");
            let write_txn = raw_db.begin_write().expect("begin write");
            {
                let mut table = write_txn.open_table(SNAPSHOTS_TABLE).expect("open table");
                let mut tampered = table
                    .get("snap-ok")
                    .expect("get")
                    .expect("exists")
                    .value()
                    .to_vec();
                let mid = tampered.len() / 2;
                tampered[mid] ^= 0x01;
                table
                    .insert("snap-ok", tampered.as_slice())
                    .expect("overwrite tampered");
            }
            write_txn.commit().expect("commit tamper");
        }

        let store = SnapshotStore::open(&db_path).expect("reopen store");
        let err = store
            .load_snapshot("snap-ok")
            .expect_err("tampered payload must fail closed");
        assert!(matches!(err, PersistenceError::ChecksumMismatch { .. }));

        let shared = SharedGraph::new(graph);
        let rb_err = store
            .rollback_snapshot("snap-ok", &shared, "should fail")
            .expect_err("rollback must reject tampered snapshot");
        assert!(matches!(rb_err, PersistenceError::ChecksumMismatch { .. }));
    }

    #[test]
    fn missing_checksum_entry_fails_closed() {
        let dir = tempdir().expect("tempdir");
        let db_path = dir.path().join("missing_cs.redb");
        let store = SnapshotStore::open(&db_path).expect("open store");
        let graph = build_synthetic_graph(4, 4, 8, 1).expect("graph");
        store
            .create_snapshot("snap-no-cs", "x", "y", &graph)
            .expect("create");
        drop(store);

        {
            let raw_db = Database::create(&db_path).expect("reopen raw");
            let write_txn = raw_db.begin_write().expect("begin write");
            {
                let mut meta = write_txn.open_table(META_TABLE).expect("meta");
                meta.remove("blake3:snap-no-cs").expect("remove checksum");
            }
            write_txn.commit().expect("commit");
        }

        let store = SnapshotStore::open(&db_path).expect("reopen");
        let err = store
            .load_snapshot("snap-no-cs")
            .expect_err("missing checksum must fail closed");
        assert!(matches!(err, PersistenceError::MissingChecksum(_)));
    }

    #[test]
    fn provenance_ledger_and_rollback_to_version_are_bit_exact_and_tamper_checked() {
        let dir = tempdir().expect("tempdir");
        let db_path = dir.path().join("prov.redb");
        let store = Arc::new(SnapshotStore::open(&db_path).expect("open store"));
        let ledger = ProvenanceLedger::new(Arc::clone(&store));
        let rollback = RollbackManager::new(Arc::clone(&store));

        let g0 = CognitiveGraph::build(
            1,
            4,
            vec![
                NodeSpec {
                    id: NodeId(0),
                    kind: NodeKind::Perception,
                    threshold: 0.2,
                    initial_state: vec![0.4; 4],
                    label: "n0".into(),
                },
                NodeSpec {
                    id: NodeId(1),
                    kind: NodeKind::Reasoner,
                    threshold: 0.2,
                    initial_state: vec![0.2; 4],
                    label: "n1".into(),
                },
            ],
            vec![Synapse::new(
                SynapseId(1),
                NodeId(0),
                NodeId(1),
                GraphDomain::CognitiveGraph,
                SynapseKind::Activation,
                0.5,
                0.05,
                0.95,
                0.5,
                LearningEligibility::VerifiedThreeFactorPlastic,
                1,
            )
            .expect("syn")],
        )
        .expect("g0");
        let v1_digest = g0.compute_canonical_digest();
        let shared = SharedGraph::new(g0.clone());

        let engine = SynapseEngine::new(PlasticityConfig::default()).expect("engine");
        let mut traces = vec![0.0_f32; 1];
        accumulate_eligibility_traces(&g0, 0.85, &[0.9, 0.8], &[0.8, 0.9], &mut traces, None)
            .expect("trace");

        let receipt = VerifiedOutcomeReceipt {
            receipt_id: "rcpt-v2".into(),
            session_id: SessionId::new([0x33; 16]),
            trace_id: "trace-v2".into(),
            reward_signal: 0.9,
            verifier_id: "pytest".into(),
            evidence_sha256: Digest256::new([0x5A; 32]),
            policy_clearance_id: "clr-ok".into(),
            verified_at_unix_ms: 1_766_868_111_000,
        };
        let commit_out = engine
            .commit_verified_outcome(&g0, &receipt, &traces, &[0.8, 0.9], None)
            .expect("commit");
        let entry = store
            .commit_plastic_transition(
                &g0,
                &commit_out.next_graph,
                &receipt,
                &commit_out.applied_updates,
                "unit test update",
            )
            .expect("persist transition");
        shared.swap(commit_out.next_graph);
        assert_eq!(entry.graph_version, 2);
        assert_eq!(ledger.load(2).expect("load entry"), entry);
        assert_eq!(ledger.list_all().expect("list").len(), 1);

        // Roll back to version 1 and assert bit-exact canonical digest.
        rollback
            .rollback_to_version(1, &shared, "restore v1")
            .expect("rollback v1");
        assert_eq!(shared.load().compute_canonical_digest(), v1_digest);

        // Unknown version fails closed.
        assert!(matches!(
            rollback.rollback_to_version(999, &shared, "missing"),
            Err(PersistenceError::VersionNotFound(999))
        ));

        // Tamper provenance ledger entry and assert fail-closed checksum rejection.
        drop(rollback);
        drop(ledger);
        drop(store);
        {
            let raw_db = Database::create(&db_path).expect("reopen raw");
            let write_txn = raw_db.begin_write().expect("write txn");
            {
                let mut tbl = write_txn
                    .open_table(PROVENANCE_LEDGER_TABLE)
                    .expect("ledger tbl");
                let mut bytes = tbl.get(2).expect("get").expect("exists").value().to_vec();
                bytes[0] ^= 0xFF;
                tbl.insert(2, bytes.as_slice()).expect("overwrite");
            }
            write_txn.commit().expect("commit tamper");
        }
        let reopened = SnapshotStore::open(&db_path).expect("reopen");
        assert!(matches!(
            reopened.load_provenance_entry(2),
            Err(PersistenceError::ChecksumMismatch { .. })
        ));
        assert!(matches!(
            reopened.verify_and_replay_provenance_ledger(),
            Err(PersistenceError::ChecksumMismatch { .. })
        ));
    }

    #[test]
    fn replay_checks_missing_checksum_and_consolidation_receipt_round_trip_and_rollback() {
        use azark_cog_graph::{
            build_consolidation_candidate, ConsolidationConfig, ProvenanceSignal,
        };
        use azark_cog_types::ConsolidationStatus;

        let dir = tempdir().expect("tempdir");
        let db_path = dir.path().join("cons.redb");
        let store = Arc::new(SnapshotStore::open(&db_path).expect("open store"));
        let ledger = ProvenanceLedger::new(Arc::clone(&store));
        let rollback = RollbackManager::new(Arc::clone(&store));

        let g0 = azark_cog_graph::build_routing_plastic_graph(8, 24, 16, 42).expect("g0");
        let shared = SharedGraph::new(g0.clone());
        let engine = SynapseEngine::new(PlasticityConfig::default()).expect("engine");

        let mut curr = g0;
        let mut traces = vec![0.0_f32; curr.num_synapses()];
        for step in 0..3u8 {
            accumulate_eligibility_traces(
                &curr,
                0.85,
                &vec![0.8; curr.num_nodes()],
                &vec![0.75; curr.num_nodes()],
                &mut traces,
                None,
            )
            .expect("traces");
            let receipt = VerifiedOutcomeReceipt {
                receipt_id: format!("rcpt-{step}"),
                session_id: SessionId::new([0x44; 16]),
                trace_id: format!("trace-{step}"),
                reward_signal: 0.85,
                verifier_id: "pytest".into(),
                evidence_sha256: Digest256::new([0x10 + step; 32]),
                policy_clearance_id: "clr-ok".into(),
                verified_at_unix_ms: 1_766_868_200_000 + step as u64,
            };
            let out = engine
                .commit_verified_outcome(
                    &curr,
                    &receipt,
                    &traces,
                    &vec![0.75; curr.num_nodes()],
                    None,
                )
                .expect("commit");
            store
                .commit_plastic_transition(
                    &curr,
                    &out.next_graph,
                    &receipt,
                    &out.applied_updates,
                    "seed",
                )
                .expect("persist");
            curr = out.next_graph;
            shared.swap(curr.clone());
        }
        assert_eq!(curr.version(), 4);
        let v4_digest = curr.compute_canonical_digest();

        let replayed = ledger.replay_verified().expect("replay verified");
        assert_eq!(replayed.verified_receipt_count, 3);
        assert_eq!(replayed.entries.len(), 3);
        assert!(replayed.consolidation_receipts.is_empty());

        let signals: Vec<ProvenanceSignal> = replayed
            .entries
            .iter()
            .flat_map(|e| {
                let r = e.receipt.reward_signal;
                let ev = e.receipt.evidence_sha256;
                e.applied_updates.iter().map(move |u| ProvenanceSignal {
                    synapse_id: u.synapse_id,
                    reward_signal: r,
                    delta_weight: u.delta_weight,
                    evidence_sha256: ev,
                })
            })
            .collect();
        let cfg = ConsolidationConfig {
            dry_run: false,
            policy_clearance_id: "clr-cons".into(),
            ..ConsolidationConfig::default()
        };
        let cand = build_consolidation_candidate(&curr, &cfg, 3, &signals).expect("candidate");
        let post_digest = cand.candidate_graph.compute_canonical_digest();
        let cons_receipt = ConsolidationReceipt {
            receipt_id: "cons-v5".into(),
            version_before: 4,
            version_after: 5,
            policy_clearance_id: "clr-cons".into(),
            reason: "unit-cons".into(),
            status: ConsolidationStatus::Applied,
            receipts_analyzed: 3,
            pruned_edges: cand.pruned_edges as u32,
            stabilized_edges: cand.stabilized_edges as u32,
            baseline_score: cand.replay_gate.baseline_score,
            candidate_score: cand.replay_gate.candidate_score,
            regression_delta: cand.replay_gate.regression_delta,
            structural_invariants_ok: cand.replay_gate.structural_invariants_ok,
            rollback_verified: false,
            pre_state_digest: v4_digest,
            post_state_digest: post_digest,
            provenance_chain_head: cand.candidate_graph.provenance_chain_head(),
            consolidated_at_unix_ms: 1_766_868_300_000,
        };
        store
            .commit_consolidation_transition(&curr, &cand.candidate_graph, &cons_receipt)
            .expect("commit consolidation");
        shared.swap(cand.candidate_graph);

        let replayed2 = ledger
            .replay_verified()
            .expect("replay after consolidation");
        assert_eq!(replayed2.verified_receipt_count, 3);
        assert_eq!(replayed2.consolidation_receipts.len(), 1);
        assert_eq!(replayed2.consolidation_receipts[0], cons_receipt);
        assert_eq!(
            ledger.load_consolidation(5).expect("load cons"),
            cons_receipt
        );

        // Rollback v5 -> v4 is bit-exact.
        rollback
            .rollback_to_version(4, &shared, "revert consolidation")
            .expect("rollback v4");
        assert_eq!(shared.load().compute_canonical_digest(), v4_digest);

        // Remove checksum for provenance v2 -> replay must fail closed.
        drop(rollback);
        drop(ledger);
        drop(store);
        {
            let raw_db = Database::create(&db_path).expect("raw db");
            let write_txn = raw_db.begin_write().expect("write");
            {
                let mut cs = write_txn
                    .open_table(PROVENANCE_CHECKSUM_TABLE)
                    .expect("cs table");
                cs.remove(2).expect("remove cs");
            }
            write_txn.commit().expect("commit");
        }
        let reopened = SnapshotStore::open(&db_path).expect("reopen");
        assert!(matches!(
            reopened.verify_and_replay_provenance_ledger(),
            Err(PersistenceError::MissingChecksum(_))
        ));
    }

    #[test]
    fn replay_rejects_deleted_intermediate_row_from_both_tables() {
        let dir = tempdir().expect("tempdir");
        let db_path = dir.path().join("gap.redb");
        let store = SnapshotStore::open(&db_path).expect("open store");
        let g0 = azark_cog_graph::build_routing_plastic_graph(8, 24, 16, 99).expect("g0");
        let engine = SynapseEngine::new(PlasticityConfig::default()).expect("engine");

        let mut curr = g0;
        let mut traces = vec![0.0_f32; curr.num_synapses()];
        for step in 0..3u8 {
            accumulate_eligibility_traces(
                &curr,
                0.85,
                &vec![0.8; curr.num_nodes()],
                &vec![0.75; curr.num_nodes()],
                &mut traces,
                None,
            )
            .expect("traces");
            let receipt = VerifiedOutcomeReceipt {
                receipt_id: format!("gap-rcpt-{step}"),
                session_id: SessionId::new([0x51; 16]),
                trace_id: format!("gap-trace-{step}"),
                reward_signal: 0.75,
                verifier_id: "pytest".into(),
                evidence_sha256: Digest256::new([0x30 + step; 32]),
                policy_clearance_id: "clr-gap".into(),
                verified_at_unix_ms: 1_766_868_400_000 + step as u64,
            };
            let out = engine
                .commit_verified_outcome(
                    &curr,
                    &receipt,
                    &traces,
                    &vec![0.75; curr.num_nodes()],
                    None,
                )
                .expect("commit");
            store
                .commit_plastic_transition(
                    &curr,
                    &out.next_graph,
                    &receipt,
                    &out.applied_updates,
                    "seed",
                )
                .expect("persist");
            curr = out.next_graph;
        }
        assert_eq!(curr.version(), 4);
        assert!(store.verify_and_replay_provenance_ledger().is_ok());
        drop(store);

        // Delete BOTH provenance row AND checksum row for intermediate version 3.
        {
            let raw_db = Database::create(&db_path).expect("raw db");
            let write_txn = raw_db.begin_write().expect("write");
            {
                let mut ledger = write_txn
                    .open_table(PROVENANCE_LEDGER_TABLE)
                    .expect("ledger");
                let mut cs = write_txn.open_table(PROVENANCE_CHECKSUM_TABLE).expect("cs");
                assert!(ledger.remove(3).expect("remove ledger v3").is_some());
                assert!(cs.remove(3).expect("remove cs v3").is_some());
            }
            write_txn.commit().expect("commit gap");
        }

        let reopened = SnapshotStore::open(&db_path).expect("reopen");
        let err = reopened
            .verify_and_replay_provenance_ledger()
            .expect_err("deleted intermediate row must fail closed");
        assert!(matches!(err, PersistenceError::ChainIntegrityViolation(_)));
    }

    #[test]
    fn consolidation_receipt_read_revalidates_checksummed_payload() {
        use azark_cog_types::ConsolidationStatus;

        let dir = tempdir().expect("tempdir");
        let db_path = dir.path().join("invalid_cons.redb");
        let store = SnapshotStore::open(&db_path).expect("open store");
        drop(store);

        // Craft a semantically invalid Applied ConsolidationReceipt (empty policy_clearance_id)
        // with a VALID matching BLAKE3 checksum.
        let bad_receipt = ConsolidationReceipt {
            receipt_id: "bad-cons-v5".into(),
            version_before: 4,
            version_after: 5,
            policy_clearance_id: String::new(),
            reason: "forged-empty-clearance".into(),
            status: ConsolidationStatus::Applied,
            receipts_analyzed: 3,
            pruned_edges: 0,
            stabilized_edges: 0,
            baseline_score: 0.5,
            candidate_score: 0.5,
            regression_delta: 0.0,
            structural_invariants_ok: true,
            rollback_verified: false,
            pre_state_digest: Digest256::new([0x11; 32]),
            post_state_digest: Digest256::new([0x22; 32]),
            provenance_chain_head: Digest256::new([0x33; 32]),
            consolidated_at_unix_ms: 1_766_868_500_000,
        };
        let payload = serde_json::to_vec(&bad_receipt).expect("serialize");
        let valid_cs = SnapshotStore::compute_blake3_digest(&payload);

        {
            let raw_db = Database::create(&db_path).expect("raw db");
            let write_txn = raw_db.begin_write().expect("write");
            {
                let mut tbl = write_txn
                    .open_table(CONSOLIDATION_LEDGER_TABLE)
                    .expect("cons tbl");
                let mut cs = write_txn
                    .open_table(CONSOLIDATION_CHECKSUM_TABLE)
                    .expect("cons cs");
                tbl.insert(5, payload.as_slice()).expect("insert");
                cs.insert(5, valid_cs.as_bytes().as_slice())
                    .expect("insert cs");
            }
            write_txn.commit().expect("commit");
        }

        let reopened = SnapshotStore::open(&db_path).expect("reopen");
        assert!(matches!(
            reopened.load_consolidation_receipt(5),
            Err(PersistenceError::ChainIntegrityViolation(_))
        ));
        assert!(matches!(
            reopened.list_consolidation_receipts(),
            Err(PersistenceError::ChainIntegrityViolation(_))
        ));
    }
}
