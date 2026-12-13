//! 3-way workspace tree merge: disjoint paths, identical SHAs, recursive deep JSON merge,
//! Histogram-weighted 3-way text merge, and deterministic conflict records (Slice 22 §3 F.2).
//!
//! Pure Rust (`#![forbid(unsafe_code)]`, Wasm-compatible, zero external C dependencies).

use std::collections::{BTreeMap, BTreeSet, HashMap};

use serde_json::{Map, Value};

use crate::blackboard::{WorkspaceBlobRef, WorkspaceConflict};
use crate::parser::Sensitivity;

/// Recursive 3-way merge of structured JSON values (`base`, `ours`, `theirs`).
///
/// * Identical values merge idempotently.
/// * If only one side changed relative to `base`, that side wins.
/// * For JSON objects: recursively merges every key (`base[k]`, `ours[k]`, `theirs[k]`), so
///   parallel branches adding or modifying disjoint nested keys merge cleanly.
/// * For JSON arrays: identical arrays merge idempotently; differing concurrent mutations to the
///   same array return `Err` (never silently interleaving positional indices).
pub fn three_way_merge_json(
    base: Option<&Value>,
    ours: Option<&Value>,
    theirs: Option<&Value>,
) -> std::result::Result<Option<Value>, String> {
    if ours == theirs {
        return Ok(ours.cloned());
    }
    if ours == base {
        return Ok(theirs.cloned());
    }
    if theirs == base {
        return Ok(ours.cloned());
    }
    match (base, ours, theirs) {
        (Some(Value::Object(b)), Some(Value::Object(o)), Some(Value::Object(t))) => {
            merge_json_objects(Some(b), o, t).map(|m| Some(Value::Object(m)))
        }
        (None, Some(Value::Object(o)), Some(Value::Object(t))) => {
            merge_json_objects(None, o, t).map(|m| Some(Value::Object(m)))
        }
        (Some(Value::Array(b)), Some(Value::Array(o)), Some(Value::Array(t))) => {
            merge_keyed_json_arrays(Some(b), o, t).map(|a| Some(Value::Array(a)))
        }
        (None, Some(Value::Array(o)), Some(Value::Array(t))) => {
            merge_keyed_json_arrays(None, o, t).map(|a| Some(Value::Array(a)))
        }
        _ => Err("conflicting scalar or type mutation in JSON".to_string()),
    }
}

/// Candidate identity keys for structured object arrays (e.g. findings, citations, tasks, files).
const ARRAY_IDENTITY_KEYS: &[&str] = &["id", "url", "key", "name", "file"];

/// Attempt a deterministic identity-keyed 3-way merge of JSON object arrays.
///
/// Succeeds only when every element across `base`, `ours`, and `theirs` is a JSON object
/// carrying a unique non-empty string value for the same identity key (first matching key in
/// `ARRAY_IDENTITY_KEYS`). Concurrent edits to the same object are recursively 3-way merged;
/// disjoint additions from both branches are preserved in deterministic order; positional or
/// primitive arrays still fail closed (`Err`).
fn merge_keyed_json_arrays(
    base: Option<&[Value]>,
    ours: &[Value],
    theirs: &[Value],
) -> std::result::Result<Vec<Value>, String> {
    let id_key = ARRAY_IDENTITY_KEYS.iter().copied().find(|&k| {
        let all_valid = |arr: &[Value]| -> bool {
            let mut seen = BTreeSet::new();
            arr.iter().all(|item| {
                item.as_object()
                    .and_then(|obj| obj.get(k))
                    .and_then(Value::as_str)
                    .filter(|s| !s.is_empty())
                    .map(|s| seen.insert(s))
                    .unwrap_or(false)
            })
        };
        base.map(all_valid).unwrap_or(true) && all_valid(ours) && all_valid(theirs)
    });

    let Some(id_key) = id_key else {
        return Err("concurrent conflicting mutations to the same JSON array".to_string());
    };

    fn index_by_id<'a>(arr: &'a [Value], id_key: &str) -> HashMap<&'a str, &'a Value> {
        arr.iter()
            .filter_map(|v| {
                v.as_object()
                    .and_then(|o| o.get(id_key))
                    .and_then(Value::as_str)
                    .map(|id| (id, v))
            })
            .collect()
    }

    let base_map = base.map(|b| index_by_id(b, id_key)).unwrap_or_default();
    let ours_map = index_by_id(ours, id_key);
    let theirs_map = index_by_id(theirs, id_key);

    // Deterministic order: base order, then new additions from `ours`, then new additions from `theirs`.
    let mut ordered_ids: Vec<&str> = Vec::new();
    let mut seen_ids: BTreeSet<&str> = BTreeSet::new();
    if let Some(b) = base {
        for v in b {
            if let Some(id) = v.as_object().and_then(|o| o.get(id_key)).and_then(Value::as_str) {
                if seen_ids.insert(id) {
                    ordered_ids.push(id);
                }
            }
        }
    }
    for v in ours.iter().chain(theirs.iter()) {
        if let Some(id) = v.as_object().and_then(|o| o.get(id_key)).and_then(Value::as_str) {
            if seen_ids.insert(id) {
                ordered_ids.push(id);
            }
        }
    }

    let mut merged = Vec::with_capacity(ordered_ids.len());
    for id in ordered_ids {
        let bv = base_map.get(id).copied();
        let ov = ours_map.get(id).copied();
        let tv = theirs_map.get(id).copied();
        match three_way_merge_json(bv, ov, tv) {
            Ok(Some(v)) => merged.push(v),
            Ok(None) => {}
            Err(why) => return Err(format!("array[{id_key}={id:?}]: {why}")),
        }
    }
    Ok(merged)
}

fn merge_json_objects(
    base: Option<&Map<String, Value>>,
    ours: &Map<String, Value>,
    theirs: &Map<String, Value>,
) -> std::result::Result<Map<String, Value>, String> {
    let mut keys: BTreeSet<&str> = BTreeSet::new();
    if let Some(b) = base {
        for k in b.keys() {
            keys.insert(k.as_str());
        }
    }
    for k in ours.keys() {
        keys.insert(k.as_str());
    }
    for k in theirs.keys() {
        keys.insert(k.as_str());
    }

    let mut out = Map::new();
    for k in keys {
        let bv = base.and_then(|b| b.get(k));
        let ov = ours.get(k);
        let tv = theirs.get(k);
        match three_way_merge_json(bv, ov, tv) {
            Ok(Some(v)) => {
                out.insert(k.to_string(), v);
            }
            Ok(None) => {}
            Err(why) => return Err(format!("key `{k}`: {why}")),
        }
    }
    Ok(out)
}

/// Pure-Rust Histogram-weighted LCS 3-way line merge (`base`, `ours`, `theirs`).
///
/// Aligns low-frequency anchor lines (Histogram weighting) to compute per-side edit hunks against
/// `base`. Non-overlapping hunks (and identical overlapping hunks) merge cleanly; overlapping
/// differing edits return `Err`.
pub fn three_way_merge_text(
    base: &str,
    ours: &str,
    theirs: &str,
) -> std::result::Result<String, String> {
    if ours == theirs {
        return Ok(ours.to_string());
    }
    if ours == base {
        return Ok(theirs.to_string());
    }
    if theirs == base {
        return Ok(ours.to_string());
    }
    let b_lines: Vec<&str> = split_lines_keep_empty(base);
    let o_lines: Vec<&str> = split_lines_keep_empty(ours);
    let t_lines: Vec<&str> = split_lines_keep_empty(theirs);

    let o_hunks = diff_hunks(&b_lines, &o_lines);
    let t_hunks = diff_hunks(&b_lines, &t_lines);

    // Merge sorted hunks against base indices [0..b_lines.len()].
    let mut out: Vec<&str> = Vec::with_capacity(b_lines.len() + 16);
    let mut pos = 0usize;
    let mut oi = 0usize;
    let mut ti = 0usize;

    while oi < o_hunks.len() || ti < t_hunks.len() {
        let next_o = o_hunks.get(oi);
        let next_t = t_hunks.get(ti);
        match (next_o, next_t) {
            (Some(oh), Some(th)) => {
                if oh.base_end < th.base_start
                    || (oh.base_end == th.base_start && oh.base_start < oh.base_end)
                {
                    out.extend_from_slice(&b_lines[pos..oh.base_start]);
                    out.extend_from_slice(&oh.replacement);
                    pos = oh.base_end;
                    oi += 1;
                } else if th.base_end < oh.base_start
                    || (th.base_end == oh.base_start && th.base_start < th.base_end)
                {
                    out.extend_from_slice(&b_lines[pos..th.base_start]);
                    out.extend_from_slice(&th.replacement);
                    pos = th.base_end;
                    ti += 1;
                } else if oh.base_start == th.base_start
                    && oh.base_end == th.base_end
                    && oh.replacement == th.replacement
                {
                    out.extend_from_slice(&b_lines[pos..oh.base_start]);
                    out.extend_from_slice(&oh.replacement);
                    pos = oh.base_end;
                    oi += 1;
                    ti += 1;
                } else {
                    return Err(format!(
                        "overlapping text edit around base lines {}..{}",
                        oh.base_start.min(th.base_start) + 1,
                        oh.base_end.max(th.base_end) + 1
                    ));
                }
            }
            (Some(oh), None) => {
                out.extend_from_slice(&b_lines[pos..oh.base_start]);
                out.extend_from_slice(&oh.replacement);
                pos = oh.base_end;
                oi += 1;
            }
            (None, Some(th)) => {
                out.extend_from_slice(&b_lines[pos..th.base_start]);
                out.extend_from_slice(&th.replacement);
                pos = th.base_end;
                ti += 1;
            }
            (None, None) => break,
        }
    }
    if pos < b_lines.len() {
        out.extend_from_slice(&b_lines[pos..]);
    }
    let mut joined = out.join("\n");
    if (base.ends_with('\n') || ours.ends_with('\n') || theirs.ends_with('\n'))
        && !joined.ends_with('\n')
        && !joined.is_empty()
    {
        joined.push('\n');
    }
    Ok(joined)
}

#[derive(Clone, Debug)]
struct Hunk<'a> {
    base_start: usize,
    base_end: usize,
    replacement: Vec<&'a str>,
}

fn split_lines_keep_empty(s: &str) -> Vec<&str> {
    if s.is_empty() {
        return Vec::new();
    }
    let trimmed = s.strip_suffix('\n').unwrap_or(s);
    trimmed.split('\n').collect()
}

/// Histogram-weighted recursive anchor matching -> edit hunks against `base`.
fn diff_hunks<'a>(base: &[&'a str], target: &[&'a str]) -> Vec<Hunk<'a>> {
    let mut anchors: Vec<(usize, usize)> = Vec::new();
    histogram_lcs(base, 0, base.len(), target, 0, target.len(), &mut anchors);
    anchors.sort_by_key(|(b, _)| *b);

    let mut hunks = Vec::new();
    let mut b_pos = 0usize;
    let mut t_pos = 0usize;
    for (ba, ta) in anchors {
        if ba > b_pos || ta > t_pos {
            hunks.push(Hunk {
                base_start: b_pos,
                base_end: ba,
                replacement: target[t_pos..ta].to_vec(),
            });
        }
        b_pos = ba + 1;
        t_pos = ta + 1;
    }
    if b_pos < base.len() || t_pos < target.len() {
        hunks.push(Hunk {
            base_start: b_pos,
            base_end: base.len(),
            replacement: target[t_pos..].to_vec(),
        });
    }
    hunks
}

fn histogram_lcs<'a>(
    base: &[&'a str],
    b0: usize,
    b1: usize,
    target: &[&'a str],
    t0: usize,
    t1: usize,
    out: &mut Vec<(usize, usize)>,
) {
    let (mut b0, mut b1, mut t0, mut t1) = (b0, b1, t0, t1);
    while b0 < b1 && t0 < t1 && base[b0] == target[t0] {
        out.push((b0, t0));
        b0 += 1;
        t0 += 1;
    }
    let mut suffix = Vec::new();
    while b0 < b1 && t0 < t1 && base[b1 - 1] == target[t1 - 1] {
        b1 -= 1;
        t1 -= 1;
        suffix.push((b1, t1));
    }
    if b0 < b1 && t0 < t1 {
        // Count occurrences in base[b0..b1]; pick the lowest-frequency line present in target
        // with the longest contiguous match run (Histogram heuristic).
        let mut b_pos_map: HashMap<&str, Vec<usize>> = HashMap::new();
        for (i, line) in base[b0..b1].iter().enumerate() {
            b_pos_map.entry(*line).or_default().push(b0 + i);
        }
        let mut best: Option<(usize, usize, usize, usize)> = None; // (freq, neg_len, bi, ti)
        for ti in t0..t1 {
            if let Some(positions) = b_pos_map.get(target[ti]) {
                let freq = positions.len();
                if freq > 64 {
                    continue;
                }
                for &bi in positions {
                    let mut len = 1usize;
                    while bi + len < b1 && ti + len < t1 && base[bi + len] == target[ti + len] {
                        len += 1;
                    }
                    let better = match best {
                        None => true,
                        Some((bf, bl, _, _)) => freq < bf || (freq == bf && len > bl),
                    };
                    if better {
                        best = Some((freq, len, bi, ti));
                    }
                }
            }
        }
        if let Some((_, len, bi, ti)) = best {
            histogram_lcs(base, b0, bi, target, t0, ti, out);
            for k in 0..len {
                out.push((bi + k, ti + k));
            }
            histogram_lcs(base, bi + len, b1, target, ti + len, t1, out);
        }
    }
    for pair in suffix.into_iter().rev() {
        out.push(pair);
    }
}

/// Full 5-tier 3-way merge of parallel branch `workspace_tree`s against `base` (Slice 22 §3 F.2).
///
/// Returns the merged `workspace_tree` or a first-class [`WorkspaceConflict`].
pub fn three_way_merge_trees<R, S>(
    base: &BTreeMap<String, WorkspaceBlobRef>,
    branches: &[(String, BTreeMap<String, WorkspaceBlobRef>)],
    read_blob: R,
    mut store_blob: S,
    now_ms: u64,
) -> std::result::Result<BTreeMap<String, WorkspaceBlobRef>, WorkspaceConflict>
where
    R: Fn(&str) -> Option<Vec<u8>>,
    S: FnMut(&[u8], &str) -> String,
{
    let mut all_paths: BTreeSet<String> = base.keys().cloned().collect();
    for (_, tree) in branches {
        for p in tree.keys() {
            all_paths.insert(p.clone());
        }
    }

    let mut merged = BTreeMap::new();
    for path in all_paths {
        let base_entry = base.get(&path);
        let base_uri = base_entry.map(|e| e.uri.as_str());

        // Collect branches that actually changed this path relative to `base`.
        let mut changed: Vec<(&str, Option<&WorkspaceBlobRef>)> = Vec::new();
        for (coord, tree) in branches {
            let cur = tree.get(&path);
            let cur_uri = cur.map(|e| e.uri.as_str());
            if cur_uri != base_uri {
                changed.push((coord.as_str(), cur));
            }
        }

        if changed.is_empty() {
            if let Some(b) = base_entry {
                merged.insert(path, b.clone());
            }
            continue;
        }
        if changed.len() == 1 {
            if let Some(entry) = changed[0].1 {
                merged.insert(path, entry.clone());
            }
            continue;
        }

        // Multiple branches changed `path`: check if all converged to the identical URI / deletion.
        let first_uri = changed[0].1.map(|e| e.uri.as_str());
        if changed.iter().all(|(_, e)| e.map(|x| x.uri.as_str()) == first_uri) {
            if let Some(entry) = changed[0].1 {
                let mut combined = entry.clone();
                combined.sensitivity = changed
                    .iter()
                    .filter_map(|(_, e)| e.map(|x| x.sensitivity))
                    .max()
                    .unwrap_or(Sensitivity::Public);
                merged.insert(path, combined);
            }
            continue;
        }

        // Modify-vs-delete or deletion conflict -> deterministic conflict.
        if changed.iter().any(|(_, e)| e.is_none()) {
            return Err(WorkspaceConflict {
                path,
                base_uri: base_uri.map(str::to_string),
                branches: changed
                    .iter()
                    .map(|(c, e)| ((*c).to_string(), e.map(|x| x.uri.clone())))
                    .collect(),
                reason: "modify-vs-delete conflict across parallel branches".to_string(),
            });
        }

        // Attempt 3-way merge sequentially across all changing branches (JSON recursive or Histogram text).
        let is_json = path.to_ascii_lowercase().ends_with(".json");
        let base_bytes = base_uri.and_then(&read_blob);
        let first_entry = changed[0].1.expect("checked non-none");
        let Some(mut acc_bytes) = read_blob(&first_entry.uri) else {
            return Err(WorkspaceConflict {
                path,
                base_uri: base_uri.map(str::to_string),
                branches: changed
                    .iter()
                    .map(|(c, e)| ((*c).to_string(), e.map(|x| x.uri.clone())))
                    .collect(),
                reason: "unable to load blob bytes for 3-way merge".to_string(),
            });
        };
        let mut max_sens = first_entry.sensitivity;

        for (_, next_opt) in &changed[1..] {
            let next_entry = next_opt.expect("checked non-none");
            max_sens = max_sens.max(next_entry.sensitivity);
            let Some(next_bytes) = read_blob(&next_entry.uri) else {
                return Err(WorkspaceConflict {
                    path,
                    base_uri: base_uri.map(str::to_string),
                    branches: changed
                        .iter()
                        .map(|(c, e)| ((*c).to_string(), e.map(|x| x.uri.clone())))
                        .collect(),
                    reason: "unable to load blob bytes for 3-way merge".to_string(),
                });
            };

            let merged_bytes = if is_json {
                let b_val = base_bytes
                    .as_deref()
                    .and_then(|b| serde_json::from_slice::<Value>(b).ok());
                let o_val = serde_json::from_slice::<Value>(&acc_bytes).ok();
                let t_val = serde_json::from_slice::<Value>(&next_bytes).ok();
                match (o_val, t_val) {
                    (Some(ov), Some(tv)) => {
                        match three_way_merge_json(b_val.as_ref(), Some(&ov), Some(&tv)) {
                            Ok(Some(mv)) => serde_json::to_vec_pretty(&mv).unwrap_or_default(),
                            Ok(None) => Vec::new(),
                            Err(why) => {
                                return Err(WorkspaceConflict {
                                    path,
                                    base_uri: base_uri.map(str::to_string),
                                    branches: changed
                                        .iter()
                                        .map(|(c, e)| ((*c).to_string(), e.map(|x| x.uri.clone())))
                                        .collect(),
                                    reason: format!("JSON 3-way merge conflict: {why}"),
                                });
                            }
                        }
                    }
                    _ => {
                        return Err(WorkspaceConflict {
                            path,
                            base_uri: base_uri.map(str::to_string),
                            branches: changed
                                .iter()
                                .map(|(c, e)| ((*c).to_string(), e.map(|x| x.uri.clone())))
                                .collect(),
                            reason: "invalid JSON in parallel branch".to_string(),
                        });
                    }
                }
            } else {
                let b_str = base_bytes
                    .as_deref()
                    .and_then(|b| std::str::from_utf8(b).ok())
                    .unwrap_or("");
                let o_str = std::str::from_utf8(&acc_bytes);
                let t_str = std::str::from_utf8(&next_bytes);
                match (o_str, t_str) {
                    (Ok(os), Ok(ts)) => match three_way_merge_text(b_str, os, ts) {
                        Ok(ms) => ms.into_bytes(),
                        Err(why) => {
                            return Err(WorkspaceConflict {
                                path,
                                base_uri: base_uri.map(str::to_string),
                                branches: changed
                                    .iter()
                                    .map(|(c, e)| ((*c).to_string(), e.map(|x| x.uri.clone())))
                                    .collect(),
                                reason: format!("text 3-way merge conflict: {why}"),
                            });
                        }
                    },
                    _ => {
                        return Err(WorkspaceConflict {
                            path,
                            base_uri: base_uri.map(str::to_string),
                            branches: changed
                                .iter()
                                .map(|(c, e)| ((*c).to_string(), e.map(|x| x.uri.clone())))
                                .collect(),
                            reason: "binary file collision across parallel branches".to_string(),
                        });
                    }
                }
            };
            acc_bytes = merged_bytes;
        }

        let mime = first_entry.mime.clone();
        let new_uri = store_blob(&acc_bytes, &mime);
        let author = format!(
            "merge:{}",
            changed
                .iter()
                .map(|(c, _)| *c)
                .collect::<Vec<_>>()
                .join("+")
        );
        merged.insert(
            path,
            WorkspaceBlobRef {
                uri: new_uri,
                size_bytes: acc_bytes.len() as u64,
                mime,
                sensitivity: max_sens,
                author_step: author,
                updated_at_ms: now_ms,
            },
        );
    }

    Ok(merged)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn recursive_json_3way_merge_combines_disjoint_nested_keys_and_rejects_array_conflicts() {
        let base = json!({"config": {"scoring": {"alpha": 1}}, "items": [1, 2]});
        let ours = json!({"config": {"scoring": {"alpha": 1, "beta": 2}}, "items": [1, 2]});
        let theirs = json!({"config": {"scoring": {"alpha": 1, "gamma": 3}}, "items": [1, 2]});
        let merged = three_way_merge_json(Some(&base), Some(&ours), Some(&theirs))
            .unwrap()
            .unwrap();
        assert_eq!(
            merged,
            json!({"config": {"scoring": {"alpha": 1, "beta": 2, "gamma": 3}}, "items": [1, 2]})
        );

        let arr_a = json!({"items": [1, 2, 3]});
        let arr_b = json!({"items": [1, 2, 4]});
        assert!(three_way_merge_json(Some(&base), Some(&arr_a), Some(&arr_b)).is_err());
    }

    #[test]
    fn histogram_text_3way_merge_combines_disjoint_hunks_and_flags_overlaps() {
        let base = "line1\nline2\nline3\nline4\nline5\n";
        let ours = "line1-edited\nline2\nline3\nline4\nline5\n";
        let theirs = "line1\nline2\nline3\nline4\nline5-edited\n";
        let merged = three_way_merge_text(base, ours, theirs).unwrap();
        assert_eq!(merged, "line1-edited\nline2\nline3\nline4\nline5-edited\n");

        let conflict_b = "line1-other\nline2\nline3\nline4\nline5\n";
        assert!(three_way_merge_text(base, ours, conflict_b).is_err());
    }

    #[test]
    fn keyed_json_array_3way_merge_combines_parallel_findings_and_disjoint_field_edits() {
        let base = json!({
            "findings": [
                {"id": "F-1", "severity": "high", "status": "open"}
            ]
        });
        let ours = json!({
            "findings": [
                {"id": "F-1", "severity": "high", "status": "open", "owner": "sec"},
                {"id": "F-2", "severity": "medium", "status": "open"}
            ]
        });
        let theirs = json!({
            "findings": [
                {"id": "F-1", "severity": "critical", "status": "open"},
                {"id": "F-3", "severity": "low", "status": "open"}
            ]
        });
        let merged = three_way_merge_json(Some(&base), Some(&ours), Some(&theirs))
            .expect("keyed object arrays merge cleanly")
            .unwrap();
        assert_eq!(
            merged,
            json!({
                "findings": [
                    {"id": "F-1", "severity": "critical", "status": "open", "owner": "sec"},
                    {"id": "F-2", "severity": "medium", "status": "open"},
                    {"id": "F-3", "severity": "low", "status": "open"}
                ]
            })
        );

        // Edge case 1: delete vs modify conflict on same id -> must fail closed (Err)
        let ours_del = json!({"findings": []});
        let theirs_mod = json!({"findings": [{"id": "F-1", "severity": "critical", "status": "open"}]});
        assert!(three_way_merge_json(Some(&base), Some(&ours_del), Some(&theirs_mod)).is_err());

        // Edge case 2: duplicate id inside one branch -> must fail closed (Err)
        let dup_ours = json!({"findings": [{"id": "F-1", "a": 1}, {"id": "F-1", "a": 2}]});
        let clean_theirs = json!({"findings": [{"id": "F-1", "b": 3}]});
        assert!(three_way_merge_json(Some(&base), Some(&dup_ours), Some(&clean_theirs)).is_err());

        // Edge case 3: missing id / mixed primitive element -> must fail closed (Err)
        let mixed_ours = json!({"findings": [{"id": "F-1"}, "raw-string"]});
        assert!(three_way_merge_json(Some(&base), Some(&mixed_ours), Some(&theirs_mod)).is_err());
    }
}
