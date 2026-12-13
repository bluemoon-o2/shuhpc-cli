//! The container webshell channel: establish a connection, run shell commands, and read output.
//!
//! Design points:
//! - The interactive loop is a single-threaded `poll(stdin, socket)` event loop with no extra threads or channels,
//!   so it shares no stdin/stdout buffering with the caller and cannot deadlock.
//! - Each command ends with a random marker, which yields the container's exit code; the platform sometimes writes the
//!   exit code to both stdout and stderr, so we take the last one that appears.

use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use fuser::Errno;
use tungstenite::client::IntoClientRequest;
use tungstenite::http::HeaderValue;
use tungstenite::stream::MaybeTlsStream;
use tungstenite::{Message, connect};

use super::{FIREFOX_UA, Ws};

// --------------------------------------------------------------------------- //
// WebSocket terminal (shared by Python exec and mount write operations)
// --------------------------------------------------------------------------- //

pub(crate) fn build_ws_url(
    base: &str,
    ns: &str,
    pod: &str,
    container: &str,
    token: &str,
) -> String {
    let ws_base = base
        .replace("https://", "wss://")
        .replace("http://", "ws://");
    format!("{ws_base}/kubegpu/ws/{ns}/{pod}/{container}/webshell/{token}")
}

pub(crate) fn connect_ws(
    base: &str,
    ns: &str,
    pod: &str,
    container: &str,
    token: &str,
) -> Result<Ws, Errno> {
    let url = build_ws_url(base, ns, pod, container, token);
    let mut req = url.into_client_request().map_err(|_| Errno::EIO)?;
    req.headers_mut()
        .insert("User-Agent", HeaderValue::from_static(FIREFOX_UA));
    req.headers_mut().insert(
        "Origin",
        HeaderValue::from_static("https://hpc5000.shu.edu.cn"),
    );
    req.headers_mut().insert(
        "Accept-Language",
        HeaderValue::from_static("zh-CN,zh;q=0.9,en-US;q=0.5,en;q=0.3"),
    );
    let (mut ws, _) = connect(req).map_err(|_| Errno::EIO)?;
    set_ws_read_timeout(&mut ws, Duration::from_millis(200));
    Ok(ws)
}

pub(crate) fn set_ws_read_timeout(ws: &mut Ws, timeout: Duration) {
    let stream = ws.get_mut();
    match stream {
        MaybeTlsStream::Plain(tcp) => {
            let _ = tcp.set_read_timeout(Some(timeout));
        }
        MaybeTlsStream::Rustls(tls) => {
            let _ = tls.sock.set_read_timeout(Some(timeout));
        }
        _ => {}
    }
}

pub(crate) fn json_stdin(data: &str) -> String {
    format!(
        r#"{{"operation":"stdin","data":{}}}"#,
        serde_json::to_string(data).unwrap_or_else(|_| "\"\"".to_string())
    )
}

/// Wait for the remote shell to be ready: after the platform establishes exec, it takes a moment to start the interactive shell,
/// so stdin sent too early is dropped; wait for the bash prompt to appear first (the banner is not a reliable signal).
/// Received data is appended to out (the caller decides whether to display it).
pub(crate) fn wait_ready(ws: &mut Ws, timeout: Duration, out: &mut String) {
    set_ws_read_timeout(ws, Duration::from_millis(200));
    let deadline = Instant::now() + timeout;
    while Instant::now() < deadline {
        let text = match ws.read().ok() {
            Some(Message::Text(t)) => t.to_string(),
            Some(Message::Close(_)) => return,
            Some(_) => continue,
            None => continue,
        };
        push_stdout(out, &text);
        if is_shell_prompt(out) {
            break;
        }
    }
}

/// Roughly check whether the end of the buffer looks like a shell prompt (`$ `, `# `, `]$ `, etc.).
pub(crate) fn is_shell_prompt(seen: &str) -> bool {
    let tail: String = seen
        .chars()
        .rev()
        .take(24)
        .collect::<Vec<_>>()
        .into_iter()
        .rev()
        .collect();
    ["$ ", "# ", "% ", "> "].iter().any(|p| tail.contains(p))
}

/// Establish a terminal session: wait for the shell → run send to write stdin → read until `{marker}=<rc>`.
///
/// Single-threaded send/receive (when sending large data, drain reads in the send callback to avoid being blocked by the peer's writes):
/// Returns (exit code, raw output, whether the marker was found).
pub(crate) fn ws_session<F>(
    base: &str,
    ns: &str,
    pod: &str,
    container: &str,
    token: &str,
    timeout: Duration,
    send: F,
) -> Result<(i32, String, bool), Errno>
where
    F: FnOnce(&mut Ws, &str, &mut String) -> Result<(), Errno>,
{
    let mut ws = connect_ws(base, ns, pod, container, token)?;
    ws.send(Message::Text(
        r#"{"operation":"resize","cols":200,"rows":50}"#.into(),
    ))
    .map_err(|_| Errno::EIO)?;

    let marker = format!(
        "__SHUHPC_RC_{}__",
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_millis())
            .unwrap_or(0)
    );

    let mut out = String::with_capacity(64 * 1024);
    wait_ready(&mut ws, Duration::from_secs(8), &mut out);
    // Disable echo: when writing the payload, the peer no longer needs to send the content back,
    // halving traffic and CPU usage for large file writes.
    let _ = ws.send(Message::Text(json_stdin("stty -echo 2>/dev/null\n")));
    set_ws_read_timeout(&mut ws, Duration::from_millis(1));

    send(&mut ws, &marker, &mut out)?;

    let mut rc: i32 = 1;
    let mut marker_found = false;
    let deadline = Instant::now() + timeout;
    loop {
        if let Some(code) = marker_rc(&out, &marker) {
            rc = code;
            marker_found = true;
            break;
        }
        if Instant::now() > deadline {
            break;
        }
        drain_ws(&mut ws, &mut out);
    }

    let _ = ws.close(None);
    let _ = ws.flush();
    Ok((rc, out, marker_found))
}

/// Parse `{marker}=<rc>` from the output received so far.
pub(crate) fn marker_rc(out: &str, marker: &str) -> Option<i32> {
    let needle = format!("{marker}=");
    let pos = out.rfind(&needle)?;
    let rest = &out[pos + needle.len()..];
    let num: String = rest
        .chars()
        .take_while(|c| c.is_ascii_digit() || *c == '-')
        .collect();
    if num.is_empty() {
        return None;
    }
    num.parse::<i32>().ok()
}

/// Extract plain text from the platform's stdout envelope.
///
/// The platform sometimes echoes a protocol envelope nested inside a stdout envelope (for example, it sends our own
/// resize packet back as ordinary output), in which case data is itself a JSON string. Such envelopes must never
/// mix into the output the user sees, otherwise fragments like `...b2.bin","rows":0,"cols` appear.
pub(crate) fn push_stdout(out: &mut String, text: &str) {
    const PREFIX: &str = "{\"operation\":\"stdout\",\"data\":\"";
    if let Some(rest) = text.strip_prefix(PREFIX) {
        if let Some(end) = rest.rfind('"') {
            let raw = &rest[..end];
            if !raw.contains('\\') {
                push_payload(out, raw);
                return;
            }
        }
    }
    if let Ok(v) = serde_json::from_str::<serde_json::Value>(text) {
        if v.get("operation").and_then(|o| o.as_str()) == Some("stdout") {
            if let Some(d) = v.get("data").and_then(|d| d.as_str()) {
                push_payload(out, d);
            }
        }
    }
}

/// Append a payload, filtering out protocol envelopes first.
fn push_payload(out: &mut String, payload: &str) {
    if is_protocol_envelope(payload) {
        log::debug!("discarding echoed protocol envelope: {payload}");
        return;
    }
    out.push_str(payload);
}

/// Check whether a piece of text has protocol envelope fragments mixed in.
///
/// Difference from [`is_protocol_envelope`]: that one requires the whole text to be an envelope (payload-level filtering),
/// while this one allows fragments stuck in the middle of normal output (line-level fallback). Both match protocol-specific shapes
/// —the quoted-comma form `","rows":`; when a program prints JSON itself it uses `{"rows":`, so it is not falsely matched.
pub(crate) fn contains_envelope_residue(s: &str) -> bool {
    const RESIDUE: [&str; 4] = [
        r#"{"operation":"#,
        r#"","operation":"#,
        r#"","rows":"#,
        r#"","cols":"#,
    ];
    RESIDUE.iter().any(|m| s.contains(m))
}

/// Check whether a piece of text is a protocol envelope rather than real output from a user's command.
pub(crate) fn is_protocol_envelope(s: &str) -> bool {
    let trimmed = s.trim();
    if !trimmed.starts_with('{') {
        return false;
    }
    // Complete JSON: let serde decide via the operation field
    if let Ok(v) = serde_json::from_str::<serde_json::Value>(trimmed) {
        return v.get("operation").is_some();
    }
    // Incomplete JSON (the platform split one frame into several): decide by characteristic fields
    trimmed.contains("\"operation\"")
        || trimmed.contains("\"rows\"")
        || trimmed.contains("\"cols\"")
}

/// Read frames that have arrived in the kernel into out, until the read times out (1 ms).
pub(crate) fn drain_ws(ws: &mut Ws, out: &mut String) {
    loop {
        match ws.read() {
            Ok(Message::Text(t)) => push_stdout(out, &t),
            Ok(Message::Close(_)) | Ok(_) => {}
            Err(_) => return,
        }
    }
}

pub(crate) fn shell_quote(s: &str) -> String {
    format!("'{}'", s.replace('\'', "'\\''"))
}

#[cfg(test)]
#[allow(non_snake_case)] // Test names spell out behavior in full words, which reads more clearly than terse names
mod tests {
    use super::*;

    #[test]
    fn shell_quote_escapes_single_quotes() {
        assert_eq!(shell_quote("plain"), "'plain'");
        assert_eq!(shell_quote("it's"), "'it'\\''s'");
    }

    #[test]
    fn marker_rc_takes_exit_code_after_last_marker() {
        // the platform echoes `<marker>=<rc>`; the same marker may appear multiple times (once each in stdout/stderr)
        let out = "noise\n__SHUHPC_RC_a1b2=0\n__SHUHPC_RC_a1b2=7\n";
        assert_eq!(marker_rc(out, "__SHUHPC_RC_a1b2"), Some(7));
        assert_eq!(marker_rc("no marker here", "__SHUHPC_RC_a1b2"), None);
        assert_eq!(marker_rc("__SHUHPC_RC_a1b2=\n", "__SHUHPC_RC_a1b2"), None);
    }

    #[test]
    fn is_shell_prompt_recognizes_prompt() {
        assert!(is_shell_prompt("root@ctr:/home/jovyan# "));
        assert!(!is_shell_prompt("still running..."));
    }

    #[test]
    fn push_stdout_parses_platform_envelope() {
        let mut out = String::new();
        push_stdout(&mut out, r#"{"operation":"stdout","data":"hello"}"#);
        assert_eq!(out, "hello");
        let mut out2 = String::new();
        push_stdout(&mut out2, r#"{"operation":"stderr","data":"x"}"#);
        assert_eq!(out2, "", "non-stdout envelopes should be ignored");
    }

    #[test]
    fn push_stdout_discards_echoed_inner_envelope() {
        // the platform echoes our own resize packet nested in a stdout envelope, which was observed to leak
        // `","rows":0,"cols` fragments
        let mut out = String::new();
        push_stdout(
            &mut out,
            r#"{"operation":"stdout","data":"{\"operation\":\"resize\",\"rows\":0,\"cols\":0}"}"#,
        );
        assert_eq!(
            out, "",
            "the inner protocol envelope should not enter the output: {out:?}"
        );

        let mut plain = String::new();
        push_stdout(
            &mut plain,
            r#"{"operation":"stdout","data":"md5sum: x: No such file"}"#,
        );
        assert_eq!(plain, "md5sum: x: No such file");
    }

    #[test]
    fn contains_envelope_residue_only_matches_protocol_shape() {
        assert!(contains_envelope_residue(r#"b2.bin","rows":0,"cols"#));
        assert!(contains_envelope_residue(
            r#"{"operation":"resize","rows":0}"#
        ));
        // JSON printed by the program itself must not be falsely matched
        assert!(!contains_envelope_residue(r#"{"rows": 12, "cols": 3}"#));
        assert!(!contains_envelope_residue("rows: 12"));
        assert!(!contains_envelope_residue("total,rows:12"));
    }

    #[test]
    fn is_protocol_envelope_distinguishes_envelope_from_output() {
        assert!(is_protocol_envelope(
            r#"{"operation":"resize","rows":0,"cols":0}"#
        ));
        assert!(is_protocol_envelope(r#"{"operation":"resize","rows"#));
        assert!(!is_protocol_envelope(
            "{\"a\": 1} is printed by the program"
        ));
        assert!(!is_protocol_envelope("plain output"));
        assert!(!is_protocol_envelope("total rows: 12"));
    }

    #[test]
    fn json_stdin_produces_valid_json() {
        let s = json_stdin("{\"a\":1}");
        assert!(s.contains("\\\"a\\\""));
        assert!(serde_json::from_str::<serde_json::Value>(&s).is_ok());
    }
}
