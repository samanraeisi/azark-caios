#![forbid(unsafe_code)]

//! `azark-cogd` — Phase P1/P3.5 deterministic Rust cognitive daemon.
//!
//! Binds a Unix Domain Socket by default on Linux/Unix
//! (`$XDG_RUNTIME_DIR/azark-core/azark-cogd.sock`, mode `0600`), or loopback
//! TCP (`127.0.0.1:50051`) on Windows or when `--tcp <addr>` /
//! `AZARK_COGD_TCP_ADDR` is supplied.
//!
//! Environment variables (overridden by CLI flags):
//! - `AZARK_COGD_SOCKET` — UDS socket path
//! - `AZARK_COGD_SNAPSHOT_DB` — `redb` snapshot database path
//! - `AZARK_COGD_TCP_ADDR` — loopback TCP bind address
//! - `AZARK_COGD_GRAPH_PROFILE` — `synthetic_frozen` (default) | `routing_plastic`

use std::net::SocketAddr;
use std::path::PathBuf;
use std::sync::Arc;

use azark_cog_bridge::{ensure_parent_dir, CognitiveEngineGrpc};
use azark_cog_graph::{build_routing_plastic_graph, build_synthetic_graph, SharedGraph};
use azark_cog_persistence::SnapshotStore;
use azark_cog_runtime::{CognitiveRuntime, RuntimeConfig};
use azark_cog_types::ResourceBudget;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum GraphProfile {
    SyntheticFrozen,
    RoutingPlastic,
}

impl GraphProfile {
    fn parse(raw: &str) -> Result<Self, Box<dyn std::error::Error + Send + Sync>> {
        match raw.trim() {
            "synthetic_frozen" => Ok(Self::SyntheticFrozen),
            "routing_plastic" => Ok(Self::RoutingPlastic),
            other => Err(format!(
                "invalid graph profile '{other}': expected 'synthetic_frozen' or 'routing_plastic'"
            )
            .into()),
        }
    }

    fn as_str(self) -> &'static str {
        match self {
            Self::SyntheticFrozen => "synthetic_frozen",
            Self::RoutingPlastic => "routing_plastic",
        }
    }
}

#[derive(Debug, PartialEq, Eq)]
struct CliArgs {
    #[cfg_attr(not(unix), allow(dead_code))]
    uds: Option<PathBuf>,
    tcp: Option<SocketAddr>,
    snapshot_db: PathBuf,
    graph_profile: GraphProfile,
    nodes: usize,
    synapses: usize,
    dim: usize,
    seed: u64,
    threads: usize,
}

fn non_empty_env<F>(get_env: &F, key: &str) -> Option<String>
where
    F: Fn(&str) -> Option<String>,
{
    get_env(key)
        .map(|v| v.trim().to_string())
        .filter(|v| !v.is_empty())
}

#[cfg(unix)]
fn default_uds_socket<F>(get_env: &F) -> PathBuf
where
    F: Fn(&str) -> Option<String>,
{
    if let Some(runtime_dir) = non_empty_env(get_env, "XDG_RUNTIME_DIR") {
        PathBuf::from(runtime_dir)
            .join("azark-core")
            .join("azark-cogd.sock")
    } else {
        std::env::temp_dir()
            .join("azark-core")
            .join("azark-cogd.sock")
    }
}

fn default_snapshot_db<F>(get_env: &F) -> PathBuf
where
    F: Fn(&str) -> Option<String>,
{
    if let Some(data_home) = non_empty_env(get_env, "XDG_DATA_HOME") {
        PathBuf::from(data_home)
            .join("azark-core")
            .join("cognitive")
            .join("snapshots.redb")
    } else if let Some(home) = non_empty_env(get_env, "HOME") {
        PathBuf::from(home)
            .join(".local")
            .join("share")
            .join("azark-core")
            .join("cognitive")
            .join("snapshots.redb")
    } else if let Some(local_app_data) = non_empty_env(get_env, "LOCALAPPDATA") {
        PathBuf::from(local_app_data)
            .join("azark-core")
            .join("cognitive")
            .join("snapshots.redb")
    } else {
        std::env::temp_dir()
            .join("azark-core")
            .join("cognitive")
            .join("snapshots.redb")
    }
}

fn parse_args_from<I, F>(
    raw_args: I,
    get_env: F,
) -> Result<CliArgs, Box<dyn std::error::Error + Send + Sync>>
where
    I: IntoIterator<Item = String>,
    F: Fn(&str) -> Option<String>,
{
    let mut args = raw_args.into_iter();
    let mut uds_cli: Option<PathBuf> = None;
    let mut tcp_cli: Option<SocketAddr> = None;
    let mut snapshot_db_cli: Option<PathBuf> = None;
    let mut graph_profile_cli: Option<GraphProfile> = None;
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
            "--uds" => uds_cli = Some(PathBuf::from(next_val()?)),
            "--tcp" => tcp_cli = Some(next_val()?.parse()?),
            "--snapshot-db" => snapshot_db_cli = Some(PathBuf::from(next_val()?)),
            "--graph-profile" => graph_profile_cli = Some(GraphProfile::parse(&next_val()?)?),
            "--nodes" => nodes = next_val()?.parse()?,
            "--synapses" => synapses = next_val()?.parse()?,
            "--dim" => dim = next_val()?.parse()?,
            "--seed" => seed = next_val()?.parse()?,
            "--threads" => threads = next_val()?.parse()?,
            other => return Err(format!("unknown argument: {other}").into()),
        }
    }

    let snapshot_db = snapshot_db_cli
        .or_else(|| non_empty_env(&get_env, "AZARK_COGD_SNAPSHOT_DB").map(PathBuf::from))
        .unwrap_or_else(|| default_snapshot_db(&get_env));

    let graph_profile = match graph_profile_cli {
        Some(profile) => profile,
        None => match non_empty_env(&get_env, "AZARK_COGD_GRAPH_PROFILE") {
            Some(raw) => GraphProfile::parse(&raw)?,
            None => GraphProfile::SyntheticFrozen,
        },
    };

    let (uds, tcp) = if let Some(addr) = tcp_cli {
        (None, Some(addr))
    } else if let Some(sock) = uds_cli {
        (Some(sock), None)
    } else if let Some(addr_str) = non_empty_env(&get_env, "AZARK_COGD_TCP_ADDR") {
        (None, Some(addr_str.parse()?))
    } else if let Some(sock_str) = non_empty_env(&get_env, "AZARK_COGD_SOCKET") {
        (Some(PathBuf::from(sock_str)), None)
    } else {
        (None, None)
    };

    Ok(CliArgs {
        uds,
        tcp,
        snapshot_db,
        graph_profile,
        nodes,
        synapses,
        dim,
        seed,
        threads,
    })
}

fn parse_args() -> Result<CliArgs, Box<dyn std::error::Error + Send + Sync>> {
    parse_args_from(std::env::args().skip(1), |key| std::env::var(key).ok())
}

async fn shutdown_signal() {
    let ctrl_c = async {
        if let Err(err) = tokio::signal::ctrl_c().await {
            tracing::warn!(error = %err, "failed to install Ctrl-C signal handler");
            std::future::pending::<()>().await;
        }
    };

    #[cfg(unix)]
    let terminate = async {
        match tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate()) {
            Ok(mut sigterm) => {
                sigterm.recv().await;
            }
            Err(err) => {
                tracing::warn!(error = %err, "failed to install SIGTERM signal handler");
                std::future::pending::<()>().await;
            }
        }
    };

    #[cfg(not(unix))]
    let terminate = std::future::pending::<()>();

    tokio::select! {
        () = ctrl_c => {
            tracing::info!("received SIGINT; shutting down azark-cogd gracefully");
        }
        () = terminate => {
            tracing::info!("received SIGTERM; shutting down azark-cogd gracefully");
        }
    }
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
    ensure_parent_dir(&cfg.snapshot_db)?;
    #[cfg(unix)]
    let resolved_uds = if cfg.tcp.is_none() {
        let sock = cfg
            .uds
            .clone()
            .unwrap_or_else(|| default_uds_socket(&|key| std::env::var(key).ok()));
        ensure_parent_dir(&sock)?;
        Some(sock)
    } else {
        None
    };

    let graph = match cfg.graph_profile {
        GraphProfile::SyntheticFrozen => {
            build_synthetic_graph(cfg.nodes, cfg.synapses, cfg.dim, cfg.seed)?
        }
        GraphProfile::RoutingPlastic => {
            build_routing_plastic_graph(cfg.nodes, cfg.synapses, cfg.dim, cfg.seed)?
        }
    };
    tracing::info!(
        graph_profile = cfg.graph_profile.as_str(),
        nodes = cfg.nodes,
        synapses = cfg.synapses,
        dim = cfg.dim,
        "initialized cognitive graph"
    );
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
        tracing::info!(
            %addr,
            snapshot_db = %cfg.snapshot_db.display(),
            "starting azark-cogd on loopback TCP"
        );
        azark_cog_bridge::serve_tcp_with_shutdown(addr, service, shutdown_signal()).await?;
    } else {
        #[cfg(unix)]
        {
            let sock = resolved_uds.expect("resolved UDS path when tcp is unset");
            tracing::info!(
                path = %sock.display(),
                snapshot_db = %cfg.snapshot_db.display(),
                "starting azark-cogd on Unix Domain Socket"
            );
            azark_cog_bridge::serve_uds_with_shutdown(&sock, service, shutdown_signal()).await?;
        }
        #[cfg(not(unix))]
        {
            let addr: SocketAddr = "127.0.0.1:50051".parse()?;
            tracing::info!(
                %addr,
                snapshot_db = %cfg.snapshot_db.display(),
                "starting azark-cogd on Windows loopback TCP fallback"
            );
            azark_cog_bridge::serve_tcp_with_shutdown(addr, service, shutdown_signal()).await?;
        }
    }

    tracing::info!("azark-cogd shutdown complete");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashMap;

    fn env_lookup(pairs: &[(&str, &str)]) -> impl Fn(&str) -> Option<String> {
        let map: HashMap<String, String> = pairs
            .iter()
            .map(|(k, v)| ((*k).to_string(), (*v).to_string()))
            .collect();
        move |key| map.get(key).cloned()
    }

    #[test]
    fn env_vars_populate_paths_and_transport() {
        let args = parse_args_from(
            vec![],
            env_lookup(&[
                ("AZARK_COGD_SOCKET", "/var/tmp/custom/cogd.sock"),
                ("AZARK_COGD_SNAPSHOT_DB", "/var/tmp/custom/snaps.redb"),
            ]),
        )
        .expect("parse_args_from");

        assert_eq!(args.uds, Some(PathBuf::from("/var/tmp/custom/cogd.sock")));
        assert_eq!(args.tcp, None);
        assert_eq!(
            args.snapshot_db,
            PathBuf::from("/var/tmp/custom/snaps.redb")
        );
    }

    #[test]
    fn env_tcp_applies_when_no_cli_transport_is_given() {
        let args = parse_args_from(
            vec![],
            env_lookup(&[
                ("AZARK_COGD_SOCKET", "/var/tmp/ignored.sock"),
                ("AZARK_COGD_TCP_ADDR", "127.0.0.1:50059"),
            ]),
        )
        .expect("parse_args_from");

        assert_eq!(args.uds, None);
        assert_eq!(args.tcp, Some("127.0.0.1:50059".parse().expect("addr")));
    }

    #[test]
    fn cli_flags_override_env_vars() {
        let args = parse_args_from(
            vec![
                "--uds".into(),
                "/var/tmp/cli/cogd.sock".into(),
                "--snapshot-db".into(),
                "/var/tmp/cli/snaps.redb".into(),
            ],
            env_lookup(&[
                ("AZARK_COGD_TCP_ADDR", "127.0.0.1:50059"),
                ("AZARK_COGD_SOCKET", "/var/tmp/env/cogd.sock"),
                ("AZARK_COGD_SNAPSHOT_DB", "/var/tmp/env/snaps.redb"),
            ]),
        )
        .expect("parse_args_from");

        assert_eq!(args.uds, Some(PathBuf::from("/var/tmp/cli/cogd.sock")));
        assert_eq!(args.tcp, None);
        assert_eq!(args.snapshot_db, PathBuf::from("/var/tmp/cli/snaps.redb"));

        let tcp_override = parse_args_from(
            vec!["--tcp".into(), "127.0.0.1:50061".into()],
            env_lookup(&[("AZARK_COGD_SOCKET", "/var/tmp/env/cogd.sock")]),
        )
        .expect("parse_args_from tcp");
        assert_eq!(tcp_override.uds, None);
        assert_eq!(
            tcp_override.tcp,
            Some("127.0.0.1:50061".parse().expect("addr"))
        );
    }

    #[test]
    fn empty_env_vars_fall_back_to_xdg_or_temp_defaults() {
        let args = parse_args_from(
            vec![],
            env_lookup(&[
                ("AZARK_COGD_SOCKET", "   "),
                ("AZARK_COGD_TCP_ADDR", ""),
                ("AZARK_COGD_SNAPSHOT_DB", ""),
                ("XDG_DATA_HOME", "/var/tmp/xdg-data"),
            ]),
        )
        .expect("parse_args_from");

        assert_eq!(args.uds, None);
        assert_eq!(args.tcp, None);
        assert_eq!(
            args.snapshot_db,
            PathBuf::from("/var/tmp/xdg-data/azark-core/cognitive/snapshots.redb")
        );
        assert_eq!(args.graph_profile, GraphProfile::SyntheticFrozen);
    }

    #[test]
    fn graph_profile_env_cli_precedence_and_validation() {
        let from_env = parse_args_from(
            vec![],
            env_lookup(&[("AZARK_COGD_GRAPH_PROFILE", "routing_plastic")]),
        )
        .expect("env profile");
        assert_eq!(from_env.graph_profile, GraphProfile::RoutingPlastic);

        let cli_override = parse_args_from(
            vec!["--graph-profile".into(), "synthetic_frozen".into()],
            env_lookup(&[("AZARK_COGD_GRAPH_PROFILE", "routing_plastic")]),
        )
        .expect("cli override profile");
        assert_eq!(cli_override.graph_profile, GraphProfile::SyntheticFrozen);

        let invalid = parse_args_from(
            vec![],
            env_lookup(&[("AZARK_COGD_GRAPH_PROFILE", "unknown_profile")]),
        );
        assert!(invalid.is_err());
    }
}
