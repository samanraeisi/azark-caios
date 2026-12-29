#![forbid(unsafe_code)]

//! `azark-cogd` — Phase P1 deterministic Rust cognitive daemon.
//!
//! Binds a Unix Domain Socket by default on Linux/Unix, or loopback TCP
//! (`127.0.0.1:50051`) on Windows or when `--tcp <addr>` is supplied.

use std::net::SocketAddr;
use std::path::PathBuf;
use std::sync::Arc;

use azark_cog_bridge::CognitiveEngineGrpc;
use azark_cog_graph::{build_synthetic_graph, SharedGraph};
use azark_cog_persistence::SnapshotStore;
use azark_cog_runtime::{CognitiveRuntime, RuntimeConfig};
use azark_cog_types::ResourceBudget;

struct CliArgs {
    #[cfg_attr(not(unix), allow(dead_code))]
    uds: Option<PathBuf>,
    tcp: Option<SocketAddr>,
    snapshot_db: PathBuf,
    nodes: usize,
    synapses: usize,
    dim: usize,
    seed: u64,
    threads: usize,
}

fn parse_args() -> Result<CliArgs, Box<dyn std::error::Error + Send + Sync>> {
    let mut args = std::env::args().skip(1);
    let mut uds: Option<PathBuf> = None;
    let mut tcp: Option<SocketAddr> = None;
    let mut snapshot_db = std::env::temp_dir().join("azark-cogd-snapshots.redb");
    let mut nodes: usize = 256;
    let mut synapses: usize = 1024;
    let mut dim: usize = 256;
    let mut seed: u64 = 42;
    let mut threads: usize = 4;

    while let Some(flag) = args.next() {
        let mut next_val = || {
            args.next()
                .ok_or_else(|| format!("missing value for argument {flag}"))
        };
        match flag.as_str() {
            "--uds" => uds = Some(PathBuf::from(next_val()?)),
            "--tcp" => tcp = Some(next_val()?.parse()?),
            "--snapshot-db" => snapshot_db = PathBuf::from(next_val()?),
            "--nodes" => nodes = next_val()?.parse()?,
            "--synapses" => synapses = next_val()?.parse()?,
            "--dim" => dim = next_val()?.parse()?,
            "--seed" => seed = next_val()?.parse()?,
            "--threads" => threads = next_val()?.parse()?,
            other => return Err(format!("unknown argument: {other}").into()),
        }
    }

    Ok(CliArgs {
        uds,
        tcp,
        snapshot_db,
        nodes,
        synapses,
        dim,
        seed,
        threads,
    })
}

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| tracing_subscriber::EnvFilter::new("info")),
        )
        .init();

    let cfg = parse_args()?;
    let graph = build_synthetic_graph(cfg.nodes, cfg.synapses, cfg.dim, cfg.seed)?;
    let shared_graph = SharedGraph::new(graph);
    let store = Arc::new(SnapshotStore::open(&cfg.snapshot_db)?);
    let runtime = Arc::new(CognitiveRuntime::new(
        shared_graph,
        RuntimeConfig {
            thread_pool_size: cfg.threads,
            default_budget: ResourceBudget {
                max_wall_time_ms: 500,
                max_wave_steps: 4,
                max_active_nodes: cfg.nodes as u32,
                max_tokens: 0,
                max_memory_mib: 64,
            },
            ..RuntimeConfig::default()
        },
    )?);

    let service = CognitiveEngineGrpc::new(runtime, store);

    if let Some(addr) = cfg.tcp {
        tracing::info!(%addr, "starting azark-cogd on loopback TCP");
        azark_cog_bridge::serve_tcp(addr, service).await?;
    } else {
        #[cfg(unix)]
        {
            let sock = cfg
                .uds
                .unwrap_or_else(|| std::env::temp_dir().join("azark-cogd.sock"));
            tracing::info!(path = %sock.display(), "starting azark-cogd on Unix Domain Socket");
            azark_cog_bridge::serve_uds(&sock, service).await?;
        }
        #[cfg(not(unix))]
        {
            let addr: SocketAddr = "127.0.0.1:50051".parse()?;
            tracing::info!(%addr, "starting azark-cogd on Windows loopback TCP fallback");
            azark_cog_bridge::serve_tcp(addr, service).await?;
        }
    }

    Ok(())
}
