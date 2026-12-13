//! Remote I/O: directory listing, file downloads, and uploads.
//!
//! Write strategy: prefer the platform's direct HTTP upload API (measured ~8MB/s); when it is unavailable, automatically fall back to
//! writing through a webshell shell command (~125KB/s). Functionality does not depend on the fast path being available.

use std::fs;
use std::path::PathBuf;
use std::time::{Duration, SystemTime};

use base64::Engine;
use base64::engine::general_purpose::STANDARD as BASE64;
use fuser::Errno;
use tungstenite::Message;

use super::Hpc5000Fs;
use crate::channel::shell::{drain_ws, json_stdin, shell_quote, ws_session};
use crate::models::{FileNode, FileTree};

impl Hpc5000Fs {
    pub(crate) fn fetch_tree(&self, path: &str) -> Vec<FileNode> {
        let now = SystemTime::now();
        {
            let cache = self.dir_cache.lock().unwrap();
            if let Some((ts, nodes)) = cache.get(path) {
                if now.duration_since(*ts).unwrap_or(Duration::from_secs(0)) < self.ttl {
                    return nodes.clone();
                }
            }
        }
        let resp = self
            .client
            .get(format!("{}/kubegpu/go/fileTree", self.base))
            .query(&[
                ("path", self.container_path(path)),
                ("namespace", self.namespace.clone()),
                ("podName", self.pod_name.clone()),
                ("containerName", self.container_name.clone()),
            ])
            .header("Authorization", self.auth_header())
            .send();

        let nodes = match resp {
            Ok(r) if r.status().is_success() => {
                let text = r.text().unwrap_or_default();
                if text.trim().is_empty() {
                    vec![]
                } else {
                    serde_json::from_str::<FileTree>(&text)
                        .map(|t| t.nodes)
                        .unwrap_or_default()
                }
            }
            _ => vec![],
        };
        self.dir_cache
            .lock()
            .unwrap()
            .insert(path.to_string(), (now, nodes.clone()));
        nodes
    }

    pub(crate) fn find_node(&self, parent: &str, name: &str) -> Option<FileNode> {
        self.fetch_tree(parent)
            .into_iter()
            .find(|n| n.name.trim_end_matches('/') == name)
    }

    pub(crate) fn download(&self, path: &str) -> Result<PathBuf, Errno> {
        let cache_file = self.cache_file(path);
        if cache_file.exists() {
            return Ok(cache_file);
        }
        let resp = self
            .client
            .get(format!("{}/kubegpu/go/download", self.base))
            .query(&[
                ("path", self.container_path(path)),
                ("namespace", self.namespace.clone()),
                ("podName", self.pod_name.clone()),
                ("containerName", self.container_name.clone()),
            ])
            .header("Authorization", self.auth_header())
            .send()
            .map_err(|_| Errno::EIO)?;
        if !resp.status().is_success() {
            return Err(Errno::EIO);
        }
        let bytes = resp.bytes().map_err(|_| Errno::EIO)?;
        if let Some(parent) = cache_file.parent() {
            fs::create_dir_all(parent).ok();
        }
        fs::write(&cache_file, &bytes).map_err(|_| Errno::EIO)?;
        Ok(cache_file)
    }

    // ---- webshell write operations ----
    pub(crate) fn shell_exec(&self, command: &str) -> Result<i32, Errno> {
        let (rc, _, _) = ws_session(
            &self.base,
            &self.namespace,
            &self.pod_name,
            &self.container_name,
            &self.token,
            Duration::from_secs(30),
            |ws, marker, _out| {
                let payload = format!("{command}; echo {marker}=$?\r");
                ws.send(Message::Text(json_stdin(&payload)))
                    .map_err(|_| Errno::EIO)
            },
        )?;
        Ok(rc)
    }

    /// Direct HTTP file upload (cpath is already an absolute path inside the container): the platform's /kubegpu/go/upload writes with dd,
    /// measured at about 7MB/s, two orders of magnitude faster than pty + base64 (~125KB/s), so it is the preferred path.
    /// Note: the API's `path` parameter is the **target directory**; the file name comes from the multipart filename.
    pub(crate) fn http_write_file(&self, cpath: &str, data: &[u8]) -> Result<(), Errno> {
        let (dir, name) = match cpath.rsplit_once('/') {
            Some(("", name)) => ("/".to_string(), name.to_string()),
            Some((d, n)) => (d.to_string(), n.to_string()),
            None => ("/".to_string(), cpath.to_string()),
        };
        if name.is_empty() {
            return Err(Errno::EINVAL);
        }
        let part = reqwest::blocking::multipart::Part::bytes(data.to_vec())
            .file_name(name)
            .mime_str("application/octet-stream")
            .map_err(|_| Errno::EINVAL)?;
        let form = reqwest::blocking::multipart::Form::new()
            .text("path", dir)
            .text("namespace", self.namespace.clone())
            .text("podName", self.pod_name.clone())
            .text("containerName", self.container_name.clone())
            .part("file", part);
        let resp = self
            .client
            .post(format!("{}/kubegpu/go/upload", self.base))
            .header("Authorization", self.auth_header())
            .multipart(form)
            .send()
            .map_err(|e| {
                log::debug!("http_upload: request failed: {e}");
                Errno::EIO
            })?;
        let status = resp.status();
        let body = resp.text().unwrap_or_default();
        if !status.is_success() {
            log::debug!("http_upload: HTTP {status} {body}");
            return Err(Errno::EIO);
        }
        Ok(())
    }

    /// Write a file: prefer direct HTTP, falling back to pty + base64 on failure (the fallback path when the API misbehaves).
    pub(crate) fn write_file(&self, cpath: &str, data: &[u8]) -> Result<(), Errno> {
        match self.http_write_file(cpath, data) {
            Ok(()) => Ok(()),
            Err(e) => {
                log::info!("HTTP upload failed ({e:?}), falling back to the webshell channel");
                match self.shell_write_file(cpath, data) {
                    Ok(0) => Ok(()),
                    _ => Err(e),
                }
            }
        }
    }

    pub(crate) fn shell_write_file(&self, cpath: &str, data: &[u8]) -> Result<i32, Errno> {
        // base64 + heredoc: binary-safe; with echo off, send in 64KB chunks,
        // draining reads between chunks so a full peer write buffer cannot block our send.
        // pty canonical mode caps a line at about 4096 bytes, so newlines must be preserved;
        // the frame itself can be large, so wrap at 76 characters and send a 64KB frame at a time.
        let raw = BASE64.encode(data);
        let mut b64 = String::with_capacity(raw.len() + raw.len() / 76 + 16);
        for chunk in raw.as_bytes().chunks(76) {
            b64.push_str(std::str::from_utf8(chunk).unwrap_or(""));
            b64.push('\n');
        }
        // A single frame must not be too large: the platform's webshell bridge limits frame size (64KB disconnects).
        // Tune with SHUHPC_WS_CHUNK; the old implementation's artificial 10ms sleep per frame has been removed,
        // relying on drain_ws for natural flow control (we read only when the peer's write buffer is full).
        let chunk_size = std::env::var("SHUHPC_WS_CHUNK")
            .ok()
            .and_then(|v| v.parse::<usize>().ok())
            .filter(|v| *v >= 1024)
            .unwrap_or(8 * 1024);
        ws_session(
            &self.base,
            &self.namespace,
            &self.pod_name,
            &self.container_name,
            &self.token,
            Duration::from_secs(300),
            |ws, marker, out| {
                let header = format!("base64 -d > {} <<'SHUHPCEOF'\n", shell_quote(cpath));
                ws.send(Message::Text(json_stdin(&header)))
                    .map_err(|_| Errno::EIO)?;
                for chunk in b64.as_bytes().chunks(chunk_size) {
                    ws.send(Message::Text(json_stdin(
                        std::str::from_utf8(chunk).unwrap_or(""),
                    )))
                    .map_err(|_| Errno::EIO)?;
                    drain_ws(ws, out);
                }
                let tail = format!("SHUHPCEOF\necho {marker}=$?\n");
                ws.send(Message::Text(json_stdin(&tail)))
                    .map_err(|_| Errno::EIO)
            },
        )
        .map(|(rc, _, _)| rc)
    }

    // ---- attribute construction ----
}
