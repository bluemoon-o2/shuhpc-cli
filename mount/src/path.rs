//! FUSE path mapping: pure functions that translate local mount-point paths into container paths.
//!
//! Only pure functions live here; no network or state, so they are easy to reason about and test in isolation.

use std::path::PathBuf;

pub(crate) fn split_path(path: &str) -> (String, String) {
    match path.rfind('/') {
        Some(0) => ("/".to_string(), path[1..].to_string()),
        Some(idx) => (path[..idx].to_string(), path[idx + 1..].to_string()),
        None => ("/".to_string(), path.to_string()),
    }
}

pub(crate) fn join_path(parent: &str, name: &str) -> String {
    if parent == "/" {
        format!("/{name}")
    } else {
        format!("{parent}/{name}")
    }
}

pub fn parent_of(path: &str) -> String {
    split_path(path).0
}

/// The location of a cached file within the local cache directory.
pub fn cache_file_for(cache_dir: &std::path::Path, fuse_path: &str) -> PathBuf {
    let rel = fuse_path.trim_start_matches('/');
    let mut p = cache_dir.to_path_buf();
    for seg in rel
        .split('/')
        .filter(|s| !s.is_empty() && *s != "." && *s != "..")
    {
        p.push(seg);
    }
    p
}

#[cfg(test)]
#[allow(non_snake_case)] // Test names spell out behavior in full words, which reads more clearly than terse names
mod tests {
    use super::*;

    #[test]
    fn split_path_handles_root_and_nested() {
        assert_eq!(split_path("/"), ("/".to_string(), "".to_string()));
        assert_eq!(
            split_path("/a/b/c.txt"),
            ("/a/b".to_string(), "c.txt".to_string())
        );
        assert_eq!(split_path("/a"), ("/".to_string(), "a".to_string()));
    }
    #[test]
    fn parent_of_returns_parent_directory() {
        assert_eq!(parent_of("/a/b/c.txt"), "/a/b");
        assert_eq!(parent_of("/a"), "/");
    }
}
