//! Zero-unsafe Rust port of `parse_skill_markdown_raw` (`skills/loader.py`).

#![forbid(unsafe_code)]

use serde_json::json;
use std::collections::HashMap;

#[derive(Clone, Debug)]
enum Scalar {
    Str(String),
    Bool(bool),
    Int(i64),
    List(Vec<Scalar>),
}

fn is_py_space(c: char) -> bool {
    c.is_whitespace() || matches!(c, '\u{001c}'..='\u{001f}')
}

fn py_trim(s: &str) -> &str {
    s.trim_matches(is_py_space)
}

fn py_trim_end(s: &str) -> &str {
    s.trim_end_matches(is_py_space)
}

fn split_py_lines(s: &str) -> Vec<&str> {
    let mut out = Vec::new();
    let mut start = 0usize;
    let mut iter = s.char_indices().peekable();
    while let Some((idx, ch)) = iter.next() {
        let is_break = matches!(
            ch,
            '\n' | '\r'
                | '\u{000b}'
                | '\u{000c}'
                | '\u{001c}'
                | '\u{001d}'
                | '\u{001e}'
                | '\u{0085}'
                | '\u{2028}'
                | '\u{2029}'
        );
        if is_break {
            out.push(&s[start..idx]);
            let mut next_start = idx + ch.len_utf8();
            if ch == '\r'
                && let Some(&(n_idx, '\n')) = iter.peek()
            {
                iter.next();
                next_start = n_idx + 1;
            }
            start = next_start;
        }
    }
    if start < s.len() {
        out.push(&s[start..]);
    }
    out
}

fn split_frontmatter(cleaned: &str) -> Option<(&str, &str)> {
    if !cleaned.starts_with("---") {
        return None;
    }
    let bytes = cleaned.as_bytes();
    let mut matches = [(0usize, 0usize); 2];
    let mut count = 0usize;
    let mut line_start = 0usize;

    loop {
        let mut line_end = line_start;
        while line_end < bytes.len() && bytes[line_end] != b'\n' {
            line_end += 1;
        }
        let line = &cleaned[line_start..line_end];
        if let Some(rest) = line.strip_prefix("---")
            && rest.bytes().all(|b| matches!(b, b' ' | b'\t' | b'\r'))
        {
            matches[count] = (line_start, line_end);
            count += 1;
            if count == 2 {
                break;
            }
        }
        if line_end >= bytes.len() {
            break;
        }
        line_start = line_end + 1;
    }

    if count == 2 {
        Some((
            &cleaned[matches[0].1..matches[1].0],
            &cleaned[matches[1].1..],
        ))
    } else {
        None
    }
}

fn strip_list_prefix(line: &str) -> Option<&str> {
    let after_lead = line.trim_start_matches(is_py_space);
    let after_dash = after_lead.strip_prefix('-')?;
    let first = after_dash.chars().next()?;
    if !is_py_space(first) {
        return None;
    }
    Some(after_dash.trim_start_matches(is_py_space))
}

fn parse_scalar(val: &str) -> Scalar {
    let v = py_trim(val);
    if v.is_empty() {
        return Scalar::Str(String::new());
    }
    if (v.starts_with('"') && v.ends_with('"')) || (v.starts_with('\'') && v.ends_with('\'')) {
        let inner = if v.len() >= 2 { &v[1..v.len() - 1] } else { "" };
        return Scalar::Str(inner.to_string());
    }
    if v.starts_with('[') && v.ends_with(']') {
        let inner = py_trim(&v[1..v.len() - 1]);
        if inner.is_empty() {
            return Scalar::List(Vec::new());
        }
        let items = inner
            .split(',')
            .filter(|part| !py_trim(part).is_empty())
            .map(parse_scalar)
            .collect();
        return Scalar::List(items);
    }
    if v.eq_ignore_ascii_case("true") {
        return Scalar::Bool(true);
    }
    if v.eq_ignore_ascii_case("false") {
        return Scalar::Bool(false);
    }
    let digits = v.strip_prefix('-').unwrap_or(v);
    if !digits.is_empty()
        && digits.bytes().all(|b| b.is_ascii_digit())
        && let Ok(n) = v.parse::<i64>()
    {
        return Scalar::Int(n);
    }
    Scalar::Str(v.to_string())
}

fn is_truthy(v: &Scalar) -> bool {
    match v {
        Scalar::Str(s) => !s.is_empty(),
        Scalar::Bool(b) => *b,
        Scalar::Int(n) => *n != 0,
        Scalar::List(items) => !items.is_empty(),
    }
}

fn scalar_to_py_repr(v: &Scalar) -> String {
    match v {
        Scalar::Str(s) => {
            if s.contains('\'') && !s.contains('"') {
                format!("\"{}\"", s.replace('\\', "\\\\"))
            } else {
                format!("'{}'", s.replace('\\', "\\\\").replace('\'', "\\'"))
            }
        }
        other => scalar_to_py_str(other),
    }
}

fn scalar_to_py_str(v: &Scalar) -> String {
    match v {
        Scalar::Str(s) => s.clone(),
        Scalar::Bool(true) => "True".to_string(),
        Scalar::Bool(false) => "False".to_string(),
        Scalar::Int(n) => n.to_string(),
        Scalar::List(items) => {
            let parts: Vec<String> = items.iter().map(scalar_to_py_repr).collect();
            format!("[{}]", parts.join(", "))
        }
    }
}

fn coerce_int(val: Option<&Scalar>, default: i64) -> i64 {
    match val {
        None => default,
        Some(Scalar::Bool(b)) => i64::from(*b),
        Some(Scalar::Int(n)) => *n,
        Some(Scalar::Str(s)) => py_trim(s).parse::<i64>().unwrap_or(default),
        Some(Scalar::List(_)) => default,
    }
}

fn extract_lower_list(
    meta: &HashMap<String, Scalar>,
    key: &str,
    default_vals: &[&str],
) -> Vec<String> {
    match meta.get(key) {
        Some(val) if is_truthy(val) => match val {
            Scalar::List(items) => items
                .iter()
                .map(|x| scalar_to_py_str(x).to_lowercase())
                .collect(),
            single => vec![scalar_to_py_str(single).to_lowercase()],
        },
        _ => default_vals.iter().map(|s| (*s).to_string()).collect(),
    }
}

/// Port of `parse_skill_markdown_raw` (`skills/loader.py`).
pub fn parse_skill_markdown_raw(
    text: String,
    default_name: Option<String>,
    path_str: Option<String>,
) -> Result<serde_json::Value, String> {
    let effective_default_name = default_name.unwrap_or_else(|| "unnamed_skill".to_string());
    let effective_path_str = path_str.unwrap_or_default();

    let cleaned = text.trim_start_matches('\u{feff}');
    let mut meta: HashMap<String, Scalar> = HashMap::new();
    let mut body = py_trim(cleaned).to_string();

    if let Some((fm_part, body_part)) = split_frontmatter(cleaned) {
        body = py_trim(body_part).to_string();
        let mut current_list_key: Option<String> = None;

        for raw_line in split_py_lines(fm_part) {
            let line = py_trim_end(raw_line);
            let trimmed = py_trim(line);
            if trimmed.is_empty() || trimmed.starts_with('#') {
                continue;
            }
            if let Some(item_raw) = strip_list_prefix(line)
                && let Some(ref key) = current_list_key
            {
                let item = parse_scalar(item_raw);
                let entry = meta
                    .entry(key.clone())
                    .or_insert_with(|| Scalar::List(Vec::new()));
                if let Scalar::List(list) = entry {
                    list.push(item);
                }
                continue;
            }
            if let Some((k_raw, v_raw)) = line.split_once(':') {
                let k = py_trim(k_raw).to_string();
                let v_str = py_trim(v_raw);
                if v_str.is_empty() {
                    meta.insert(k.clone(), Scalar::List(Vec::new()));
                    current_list_key = Some(k);
                } else {
                    meta.insert(k, parse_scalar(v_str));
                    current_list_key = None;
                }
            }
        }
    }

    let name = match meta.get("name") {
        Some(v) if is_truthy(v) => py_trim(&scalar_to_py_str(v)).to_string(),
        _ => py_trim(&effective_default_name).to_string(),
    };
    let description = match meta.get("description") {
        Some(v) if is_truthy(v) => py_trim(&scalar_to_py_str(v)).to_string(),
        _ => String::new(),
    };
    let tiers = extract_lower_list(&meta, "tiers", &["agent"]);
    let domains = extract_lower_list(&meta, "domains", &["general"]);
    let triggers = extract_lower_list(&meta, "triggers", &[]);
    let priority = coerce_int(meta.get("priority"), 50);
    let max_tokens = coerce_int(meta.get("max_tokens"), 250);
    let source = match meta.get("source") {
        Some(v) => scalar_to_py_str(v),
        None => "azark-native".to_string(),
    };

    Ok(json!({
        "name": name,
        "description": description,
        "tiers": tiers,
        "domains": domains,
        "triggers": triggers,
        "priority": priority,
        "max_tokens": max_tokens,
        "source": source,
        "path": effective_path_str,
        "body": body,
    }))
}
