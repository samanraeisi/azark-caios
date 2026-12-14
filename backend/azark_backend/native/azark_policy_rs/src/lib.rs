use pyo3::prelude::*;
use std::path::{Component, Path, PathBuf};

const AUTONOMOUS_ALLOWED_TOOLS: &[&str] = &[
    "workspace_list_files",
    "sandbox_read_file",
    "sandbox_propose_patch",
    "sandbox_apply_patch",
    "write_file",
    "read_file",
    "grep_search",
    "git_status_inspect",
    "bounded_pytest",
    "kiwix_search",
    "code_intelligence",
    "hardware_telemetry",
    "hardware_control",
    "atlas_profile_dataset",
    "atlas_summarize_artifact",
];

const OPERATOR_EXTRA_TOOLS: &[&str] = &[
    "workspace_tool",
    "filesystem_tool",
    "opencode_tool",
    "webops_tool",
    "browser_tool",
    "economic_calendar_tool",
    "atlas_run_experiment",
    "terminal_exec",
];

const OPERATOR_HW_ACTIONS: &[&str] = &[
    "snapshot",
    "evict_vram",
    "set_process_nice",
    "cpu_epp",
    "amd_dpm",
    "zram_compact",
];

const ADMIN_HW_ACTIONS: &[&str] = &[
    "snapshot",
    "evict_vram",
    "set_process_nice",
    "cpu_governor",
    "cpu_epp",
    "amd_dpm",
    "nvidia_power_limit",
    "zram_compact",
    "drop_caches",
];

const CATASTROPHIC_COMMAND_PATTERNS: &[&str] = &[
    "rm -rf /",
    "mkfs.",
    "dd if=/dev/zero of=/dev/",
    ":(){ :|:& };:",
];

const AUTONOMOUS_FORBIDDEN_SUBSTRINGS: &[&str] = &[
    "rm -rf",
    "sudo ",
    "git push",
    "git reset --hard",
    "chmod ",
    "chown ",
    "systemctl",
    "mkfs",
    "dd if=",
    "curl ",
    "wget ",
];

fn is_autonomous_tool(tool: &str) -> bool {
    AUTONOMOUS_ALLOWED_TOOLS.contains(&tool)
}

fn is_operator_tool(tool: &str) -> bool {
    is_autonomous_tool(tool) || OPERATOR_EXTRA_TOOLS.contains(&tool)
}

fn resolve_path_like_python(path: &Path) -> std::io::Result<PathBuf> {
    let abs = if path.is_absolute() {
        path.to_path_buf()
    } else {
        std::env::current_dir()?.join(path)
    };
    if let Ok(canon) = std::fs::canonicalize(&abs) {
        return Ok(canon);
    }
    let mut resolved = PathBuf::new();
    for comp in abs.components() {
        match comp {
            Component::Prefix(p) => resolved.push(p.as_os_str()),
            Component::RootDir => resolved.push(comp.as_os_str()),
            Component::CurDir => {}
            Component::ParentDir => {
                resolved.pop();
            }
            Component::Normal(part) => {
                resolved.push(part);
                if let Ok(canon) = std::fs::canonicalize(&resolved) {
                    resolved = canon;
                }
            }
        }
    }
    Ok(resolved)
}

fn check_branch_inner(branch: &str, allowed_prefixes: &[String]) -> (bool, String) {
    let trimmed = branch.trim();
    if trimmed.is_empty()
        || matches!(trimmed, "main" | "master" | "HEAD")
        || !allowed_prefixes
            .iter()
            .any(|prefix| trimmed.starts_with(prefix.as_str()))
    {
        return (
            false,
            format!(
                "active branch '{}' is outside allowed prefixes {:?}",
                trimmed, allowed_prefixes
            ),
        );
    }
    (true, String::new())
}

fn scan_command_inner(strings: &[String], mode: &str) -> (bool, String) {
    if mode.eq_ignore_ascii_case("AUTONOMOUS_SANDBOX") || mode.eq_ignore_ascii_case("autonomous") {
        for val in strings {
            let low = val.to_ascii_lowercase();
            for pat in AUTONOMOUS_FORBIDDEN_SUBSTRINGS {
                if low.contains(pat) {
                    return (
                        false,
                        format!("forbidden command pattern '{}' in arguments", pat),
                    );
                }
            }
        }
        return (true, String::new());
    }

    let joined = strings.join(" ").to_ascii_lowercase();
    for pat in CATASTROPHIC_COMMAND_PATTERNS {
        if joined.contains(pat) {
            return (false, format!("catastrophic command pattern '{}'", pat));
        }
    }
    (true, String::new())
}

fn validate_path_inner(
    target_path: &str,
    workspace_root: &str,
    join_relative: bool,
    mode: &str,
) -> (bool, String) {
    let resolved_ws = match resolve_path_like_python(Path::new(workspace_root)) {
        Ok(p) => p,
        Err(e) => return (false, format!("workspace resolution failed: {}", e)),
    };

    let tgt = Path::new(target_path);
    let candidate = if join_relative && !tgt.is_absolute() {
        resolved_ws.join(tgt)
    } else {
        tgt.to_path_buf()
    };

    let resolved_target = match resolve_path_like_python(&candidate) {
        Ok(p) => p,
        Err(e) => return (false, format!("path resolution failed: {}", e)),
    };

    if !resolved_target.starts_with(&resolved_ws) {
        return (
            false,
            format!(
                "{} is outside {}",
                resolved_target.display(),
                resolved_ws.display()
            ),
        );
    }

    if mode.eq_ignore_ascii_case("autonomous") {
        if let Ok(rel) = resolved_target.strip_prefix(&resolved_ws) {
            let has_git = rel
                .components()
                .any(|c| matches!(c, Component::Normal(s) if s == ".git"));
            let fname = resolved_target
                .file_name()
                .and_then(|n| n.to_str())
                .unwrap_or("")
                .to_ascii_lowercase();
            if has_git
                || fname == ".env"
                || fname.starts_with(".env.")
                || fname.ends_with(".pem")
                || fname.ends_with(".key")
                || fname.ends_with(".keystore")
                || fname.ends_with(".jks")
                || fname.ends_with(".p12")
                || fname.ends_with(".pfx")
            {
                return (
                    false,
                    format!("protected path blocked: {}", resolved_target.display()),
                );
            }
        }
    } else if mode.eq_ignore_ascii_case("operator") {
        let fname = resolved_target
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("");
        let has_git = resolved_target
            .components()
            .any(|c| matches!(c, Component::Normal(s) if s == ".git"));
        let low = fname.to_ascii_lowercase();
        if fname == ".env"
            || fname == ".env.local"
            || low.ends_with(".keystore")
            || low.ends_with(".jks")
            || low.ends_with(".p12")
            || low.ends_with(".pfx")
            || has_git
        {
            return (
                false,
                format!("protected file blocked: {}", resolved_target.display()),
            );
        }
    }

    (true, String::new())
}

#[pyfunction]
fn check_autonomous_branch(branch: &str, allowed_prefixes: Vec<String>) -> (bool, String) {
    check_branch_inner(branch, &allowed_prefixes)
}

#[pyfunction]
fn scan_command_safety(strings: Vec<String>, mode: &str) -> (bool, String) {
    scan_command_inner(&strings, mode)
}

#[pyfunction]
fn validate_workspace_path(
    target_path: &str,
    workspace_root: &str,
    join_relative: bool,
    mode: &str,
) -> (bool, String) {
    validate_path_inner(target_path, workspace_root, join_relative, mode)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn evaluate_autonomous_policy(
    tool_name: &str,
    flat_strings: Vec<String>,
    target_paths: Vec<String>,
    workspace_root: &str,
    branch: &str,
    allowed_branch_prefixes: Vec<String>,
    temp_c: Option<f64>,
    max_gpu_temp_c: f64,
) -> (bool, String) {
    let (ok, reason) = check_branch_inner(branch, &allowed_branch_prefixes);
    if !ok {
        return (false, reason);
    }

    if let Some(t) = temp_c {
        if t >= max_gpu_temp_c {
            return (
                false,
                format!(
                    "thermal circuit breaker tripped: GPU {:.1}C >= {:.1}C",
                    t, max_gpu_temp_c
                ),
            );
        }
    }

    let norm_tool = tool_name.trim().to_ascii_lowercase();
    if !is_autonomous_tool(&norm_tool) {
        return (false, format!("tool '{}' is not allowlisted", tool_name));
    }

    let (cmd_ok, cmd_reason) = scan_command_inner(&flat_strings, "autonomous");
    if !cmd_ok {
        return (false, cmd_reason);
    }

    for path in &target_paths {
        let (p_ok, p_reason) = validate_path_inner(path, workspace_root, true, "autonomous");
        if !p_ok {
            return (false, p_reason);
        }
    }

    (true, String::new())
}

#[pyfunction]
fn evaluate_role_policy(
    profile: &str,
    tool_name: &str,
    hw_action: &str,
    flat_strings: Vec<String>,
    target_paths: Vec<String>,
    workspace_root: &str,
    temp_c: Option<f64>,
) -> (bool, String) {
    let prof = profile.trim().to_ascii_uppercase();
    let norm_tool = tool_name.trim().to_ascii_lowercase();
    let norm_hw = hw_action.trim().to_ascii_lowercase();

    let (cmd_ok, cmd_reason) = scan_command_inner(&flat_strings, &prof);
    if !cmd_ok {
        return (false, cmd_reason);
    }

    let max_temp = if prof == "OPERATOR_REALTIME" {
        84.0
    } else {
        86.0
    };
    if let Some(t) = temp_c {
        if t >= max_temp && norm_tool != "hardware_control" {
            return (
                false,
                format!("thermal guard tripped ({:.1}C >= {:.1}C)", t, max_temp),
            );
        }
    }

    if prof == "OPERATOR_REALTIME" {
        if !is_operator_tool(&norm_tool) {
            return (
                false,
                format!(
                    "OPERATOR_REALTIME denied tool '{}' (requires INTERACTIVE_ADMIN)",
                    tool_name
                ),
            );
        }
        if norm_tool == "hardware_control" && !OPERATOR_HW_ACTIONS.contains(&norm_hw.as_str()) {
            return (
                false,
                format!(
                    "OPERATOR_REALTIME denied hardware_control action '{}'",
                    norm_hw
                ),
            );
        }
        for path in &target_paths {
            let (p_ok, p_reason) = validate_path_inner(path, workspace_root, true, "operator");
            if !p_ok {
                return (false, p_reason);
            }
        }
        return (true, String::new());
    }

    if prof == "INTERACTIVE_ADMIN" {
        if norm_tool == "hardware_control"
            && !norm_hw.is_empty()
            && !ADMIN_HW_ACTIONS.contains(&norm_hw.as_str())
        {
            return (
                false,
                format!(
                    "INTERACTIVE_ADMIN denied unrecognized hardware_control action '{}'",
                    norm_hw
                ),
            );
        }
        return (true, String::new());
    }

    (false, format!("unknown execution profile '{}'", profile))
}

#[pymodule]
fn _native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(check_autonomous_branch, m)?)?;
    m.add_function(wrap_pyfunction!(scan_command_safety, m)?)?;
    m.add_function(wrap_pyfunction!(validate_workspace_path, m)?)?;
    m.add_function(wrap_pyfunction!(evaluate_autonomous_policy, m)?)?;
    m.add_function(wrap_pyfunction!(evaluate_role_policy, m)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    #[test]
    fn branch_guard_enforces_prefixes() {
        let prefixes = vec![
            "azark/nightly-".to_string(),
            "azark/bench-".to_string(),
            "azark/mission-".to_string(),
        ];
        assert!(!check_branch_inner("main", &prefixes).0);
        assert!(!check_branch_inner("master", &prefixes).0);
        assert!(!check_branch_inner("HEAD", &prefixes).0);
        assert!(!check_branch_inner("feat/other", &prefixes).0);
        assert!(check_branch_inner("azark/nightly-20261130", &prefixes).0);
    }

    #[test]
    fn command_scanner_blocks_destructive_patterns() {
        assert!(!scan_command_inner(&["sudo rm -rf /tmp/x".to_string()], "autonomous").0);
        assert!(!scan_command_inner(&["git push origin main".to_string()], "autonomous").0);
        assert!(scan_command_inner(&["pytest tests/security/".to_string()], "autonomous").0);
        assert!(!scan_command_inner(&["rm -rf /".to_string()], "INTERACTIVE_ADMIN").0);
        assert!(scan_command_inner(&["ls -la".to_string()], "INTERACTIVE_ADMIN").0);
    }

    #[test]
    fn workspace_path_blocks_escapes_and_secrets() {
        let ws = std::env::temp_dir().join(format!("azark_policy_test_{}", std::process::id()));
        let _ = fs::remove_dir_all(&ws);
        fs::create_dir_all(ws.join("src")).unwrap();
        let ws_str = ws.to_string_lossy().to_string();

        assert!(validate_path_inner("src/new_file.py", &ws_str, true, "autonomous").0);
        assert!(!validate_path_inner("../escape.py", &ws_str, true, "autonomous").0);
        assert!(!validate_path_inner(".git/config", &ws_str, true, "autonomous").0);
        assert!(!validate_path_inner(".env.local", &ws_str, true, "autonomous").0);
        assert!(!validate_path_inner("keys/server.pem", &ws_str, true, "autonomous").0);
        assert!(!validate_path_inner(".env", &ws_str, true, "operator").0);

        let _ = fs::remove_dir_all(&ws);
    }

    #[test]
    fn role_policy_enforces_ceilings_and_thermals() {
        let ws = std::env::temp_dir().to_string_lossy().to_string();
        assert!(
            evaluate_role_policy(
                "OPERATOR_REALTIME",
                "terminal_exec",
                "",
                vec!["pytest".to_string()],
                vec![],
                &ws,
                Some(70.0),
            )
            .0
        );
        assert!(
            !evaluate_role_policy(
                "OPERATOR_REALTIME",
                "terminal_exec",
                "",
                vec!["pytest".to_string()],
                vec![],
                &ws,
                Some(85.0),
            )
            .0
        );
        assert!(
            evaluate_role_policy(
                "OPERATOR_REALTIME",
                "hardware_control",
                "cpu_epp",
                vec![],
                vec![],
                &ws,
                Some(85.0),
            )
            .0
        );
        assert!(
            !evaluate_role_policy(
                "OPERATOR_REALTIME",
                "hardware_control",
                "drop_caches",
                vec![],
                vec![],
                &ws,
                Some(65.0),
            )
            .0
        );
        assert!(
            evaluate_role_policy(
                "INTERACTIVE_ADMIN",
                "hardware_control",
                "drop_caches",
                vec![],
                vec![],
                &ws,
                Some(65.0),
            )
            .0
        );
    }
}
