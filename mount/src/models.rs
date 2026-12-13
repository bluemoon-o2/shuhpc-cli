//! Data models for the platform's file-tree API (/kubegpu/go/fileTree).

use serde::Deserialize;

// --------------------------------------------------------------------------- //
// File-tree model
// --------------------------------------------------------------------------- //

#[derive(Deserialize, Debug)]
pub struct FileTree {
    #[serde(rename = "Nodes", default)]
    pub nodes: Vec<FileNode>,
}

#[derive(Deserialize, Clone, Debug)]
pub struct FileNode {
    #[serde(rename = "Name")]
    pub name: String,
    #[serde(rename = "IsDir", default)]
    pub is_dir: bool,
    #[serde(rename = "Size", default, deserialize_with = "de_size")]
    pub size: Option<u64>,
}

fn de_size<'de, D>(d: D) -> Result<Option<u64>, D::Error>
where
    D: serde::Deserializer<'de>,
{
    let v = serde_json::Value::deserialize(d)?;
    match v {
        serde_json::Value::Number(n) => n
            .as_u64()
            .map(Some)
            .ok_or_else(|| serde::de::Error::custom("Size is not a valid number")),
        serde_json::Value::String(s) => Ok(parse_size(&s)),
        _ => Ok(None),
    }
}

pub(crate) fn parse_size(s: &str) -> Option<u64> {
    let s = s.trim();
    if let Ok(v) = s.parse::<u64>() {
        return Some(v);
    }
    if s.is_empty() {
        return None;
    }
    let (num, unit) = s.split_at(s.len() - 1);
    let mult = match unit {
        "K" | "k" => 1024u64,
        "M" | "m" => 1024u64 * 1024,
        "G" | "g" => 1024u64 * 1024 * 1024,
        "T" | "t" => 1024u64 * 1024 * 1024 * 1024,
        _ => 1u64,
    };
    num.trim()
        .parse::<f64>()
        .ok()
        .map(|v| (v * mult as f64) as u64)
}

#[cfg(test)]
#[allow(non_snake_case)] // Test names spell out behavior in full words, which reads more clearly than terse names
mod tests {
    use super::*;

    #[test]
    fn parse_size_parses_bytes_and_units() {
        assert_eq!(parse_size("512"), Some(512));
        assert_eq!(parse_size("1.5G"), Some(1_610_612_736));
        assert_eq!(parse_size("2M"), Some(2 * 1024 * 1024));
        assert_eq!(parse_size(""), None);
    }

    #[test]
    fn file_tree_tolerates_empty_nodes() {
        let json = r#"{"Nodes":[]}"#;
        let tree: FileTree = serde_json::from_str(json).expect("should parse successfully");
        assert!(tree.nodes.is_empty());
        let json2 = r#"{}"#;
        let tree2: FileTree =
            serde_json::from_str(json2).expect("should still parse when fields are missing");
        assert!(tree2.nodes.is_empty());
    }
}
