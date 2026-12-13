//! The `exec` subcommand: run a single command in the container, or take over the terminal for an interactive session.
//!
//! Two modes:
//! - Single command: run it, print the output, and exit with the container's exit code; suitable for scripts and agents
//! - Interactive: hand the current process's stdio directly to the webshell, so the exit code passes through naturally
//!
//! Output carries the container shell's startup noise (blank lines, echoed prompts), so everything is passed through
//! `clean_term_output` before being handed to the caller.

use std::io::Write as _;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

use fuser::Errno;
use tungstenite::Message;
use tungstenite::error::Error as WsError;
use tungstenite::stream::MaybeTlsStream;

use crate::channel::Ws;
use crate::channel::shell::{
    connect_ws, contains_envelope_residue, is_protocol_envelope, is_shell_prompt, json_stdin,
    push_stdout, set_ws_read_timeout, ws_session,
};
use crate::cli::ExecArgs;

// --------------------------------------------------------------------------- //
// exec subcommand: interactive terminal + single-command execution
// --------------------------------------------------------------------------- //

static WINCH: AtomicBool = AtomicBool::new(false);

extern "C" fn on_winch(_: libc::c_int) {
    WINCH.store(true, Ordering::SeqCst);
}

pub fn exec_run_command(args: &ExecArgs, token: &str) -> i32 {
    let (mut rc, out, marker_found) = match ws_session(
        &args.base,
        &args.namespace,
        &args.pod_name,
        &args.container_name,
        token,
        args.timeout(),
        |ws, marker, _out| {
            let cmd = args.command.as_deref().unwrap_or("");
            let payload = format!("{cmd}\necho {marker}=$?\n");
            ws.send(Message::Text(json_stdin(&payload)))
                .map_err(|_| Errno::EIO)
        },
    ) {
        Ok(v) => v,
        Err(_) => return 1,
    };
    let text = clean_term_output(&out, args.command.as_deref().unwrap_or(""));
    if !text.is_empty() {
        println!("{text}");
    }
    if !marker_found {
        if let Some(code) = parse_terminated_rc(&out) {
            rc = code;
        }
    }
    rc
}

/// When the command itself terminates the remote shell (e.g. `exit 7`), the marker is never received;
/// the platform writes the real exit code into an error line, which we parse as a fallback.
pub fn parse_terminated_rc(out: &str) -> Option<i32> {
    let idx = out.rfind("terminated with exit code ")?;
    let rest = &out[idx + "terminated with exit code ".len()..];
    let num: String = rest.chars().take_while(|c| c.is_ascii_digit()).collect();
    num.parse::<i32>().ok()
}

/// Background job notifications emitted by the shell itself, e.g. `[1] 15632` / `[1]+ Done`.
/// These are not command output; echoing them to the caller only pollutes the stdout an agent reads.
fn is_job_notice(s: &str) -> bool {
    let s = s.trim_start();
    let Some(rest) = s.strip_prefix('[') else {
        return false;
    };
    let digits = rest.chars().take_while(|c| c.is_ascii_digit()).count();
    if digits == 0 {
        return false;
    }
    let rest = &rest[digits..];
    let Some(rest) = rest.strip_prefix(']') else {
        return false;
    };
    let rest = rest
        .strip_prefix('+')
        .or_else(|| rest.strip_prefix('-'))
        .unwrap_or(rest);
    let body = rest.trim();
    if !body.is_empty() && body.chars().all(|c| c.is_ascii_digit()) {
        return true;
    }
    matches!(
        body.split_whitespace().next().unwrap_or(""),
        "Done" | "Running" | "Stopped" | "Terminated" | "Killed" | "Suspended"
    )
}

pub fn clean_term_output(raw: &str, command: &str) -> String {
    let text = raw.replace("\r\n", "\n").replace("\r", "\n");
    let mut out = String::new();
    let mut seen_content = false;
    for line in text.split('\n') {
        let stripped = strip_ansi(line);
        // Shell startup emits one or two blank lines first; these are not command output.
        if !seen_content && stripped.trim().is_empty() {
            continue;
        }
        if is_job_notice(&stripped) {
            continue;
        }
        if stripped.contains(command) && stripped.contains("$?") {
            continue;
        }
        if stripped.contains(":~$") || stripped.contains(":/$") {
            continue;
        }
        if stripped.contains("__SHUHPC_RC_") {
            continue;
        }
        // Protocol envelope fragments: the platform occasionally echoes a split frame; push_stdout already filters complete
        // envelopes, so here is a second fallback, otherwise users see things like `...b2.bin","rows":0,"cols`.
        // The cost is that such lines are dropped entirely, but real output rarely has the protocol-specific `","rows":` shape.
        if is_protocol_envelope(&stripped) || contains_envelope_residue(&stripped) {
            continue;
        }
        seen_content = true;
        out.push_str(&stripped);
        out.push('\n');
    }
    out.trim_end_matches('\n').to_string()
}

pub fn strip_ansi(s: &str) -> String {
    let mut out = String::new();
    let mut chars = s.chars().peekable();
    while let Some(c) = chars.next() {
        if c == '\x1b' {
            if chars.peek() == Some(&'[') {
                chars.next();
                for c2 in chars.by_ref() {
                    if c2.is_ascii_alphabetic() {
                        break;
                    }
                }
            } else {
                out.push(c);
            }
        } else {
            out.push(c);
        }
    }
    out
}

/// Interactive terminal: a single-threaded poll event loop.
///
/// No "reader thread + channel + main thread": that would add two copies and two wakeups per frame,
/// and because std::sync::Mutex is unfair when send and receive share a lock, the sender can be starved by the reader.
/// Here stdin and the socket are polled together and send/receive run on one thread, with no lock and no extra copies;
/// output is flushed in batches per iteration (one iteration may aggregate several frames).
pub fn exec_interactive(args: &ExecArgs, token: &str) -> i32 {
    let mut ws = match connect_ws(
        &args.base,
        &args.namespace,
        &args.pod_name,
        &args.container_name,
        token,
    ) {
        Ok(ws) => ws,
        Err(_) => return 1,
    };

    log::debug!("terminal: connected, waiting for the shell to be ready");
    send_resize(&mut ws);

    unsafe {
        libc::signal(libc::SIGWINCH, on_winch as *const () as libc::sighandler_t);
    }

    // raw mode + non-blocking stdin: read only after poll reports readiness, so read never blocks
    let fd = 0;
    let mut old: libc::termios = unsafe { std::mem::zeroed() };
    let raw = unsafe { libc::tcgetattr(fd, &mut old) } == 0;
    if raw {
        let mut raw_t = old;
        unsafe { libc::cfmakeraw(&mut raw_t) };
        unsafe { libc::tcsetattr(fd, libc::TCSADRAIN, &raw_t) };
    }
    let old_flags = unsafe { libc::fcntl(fd, libc::F_GETFL) };
    if old_flags >= 0 {
        unsafe { libc::fcntl(fd, libc::F_SETFL, old_flags | libc::O_NONBLOCK) };
    }

    let mut ready = false;
    let ready_deadline = Instant::now() + Duration::from_secs(10);
    // poll handles waiting; the socket read timeout is only a fallback for when the kernel has no data but TLS has decrypted some
    set_ws_read_timeout(&mut ws, Duration::from_millis(1));

    let sock_fd = ws_socket_fd(&ws);
    let mut stdin_buf = [0u8; 8192];
    let mut out_buf = String::with_capacity(16384);
    let mut pending = String::new();
    let mut prompt_tail = String::new();
    let mut lines_sent = 0usize;
    let mut prompts_seen = 0usize;
    let mut eof_at: Option<Instant> = None;
    let mut stdin_eof = false;

    let rc = 'outer: loop {
        // ---- wait: poll stdin and the socket together ----
        let mut fds = [
            libc::pollfd {
                fd,
                events: libc::POLLIN,
                revents: 0,
            },
            libc::pollfd {
                fd: sock_fd.unwrap_or(-1),
                events: libc::POLLIN,
                revents: 0,
            },
        ];
        // Once stdin has reached EOF, stop watching it: POLLHUP makes poll return immediately, causing a busy loop
        let nfds: libc::nfds_t = if sock_fd.is_some() && !stdin_eof {
            2
        } else {
            1
        };
        let timeout_ms = if stdin_eof { 50 } else { 200 };
        let n = unsafe { libc::poll(fds.as_mut_ptr(), nfds, timeout_ms) };
        if n < 0 {
            if unsafe { *libc::__errno_location() } == libc::EINTR {
                continue; // interrupted by a signal
            }
            break 1;
        }
        let stdin_ready = !stdin_eof && n > 0 && fds[0].revents != 0;
        let sock_ready = n > 0
            && (if nfds == 2 {
                fds[1].revents != 0
            } else {
                fds[0].revents != 0
            });

        // ---- receive: drain all frames already in the kernel into a local buffer at once (no per-frame flush) ----
        if sock_ready || n == 0 {
            loop {
                match ws.read() {
                    Ok(Message::Text(t)) => push_stdout(&mut out_buf, &t),
                    Ok(Message::Close(_)) => {
                        log::debug!("loop: close frame");
                        break 'outer 0;
                    }
                    Ok(_) => {}
                    Err(WsError::Io(e))
                        if matches!(
                            e.kind(),
                            std::io::ErrorKind::WouldBlock | std::io::ErrorKind::TimedOut
                        ) =>
                    {
                        break; // drained
                    }
                    Err(e) => {
                        log::debug!("loop: fatal read error: {e}");
                        break 'outer 0;
                    }
                }
            }
        }
        if !out_buf.is_empty() {
            let mut just_ready = false;
            if !ready && is_shell_prompt(&out_buf) {
                ready = true;
                just_ready = true;
                // record the prompt tail so we can tell later whether the command has finished
                let n = out_buf.len().min(16);
                prompt_tail = out_buf[out_buf.len() - n..].to_string();
            }
            // After each input line is executed, the shell prints one prompt;
            // seeing lines_sent prompts means all commands have run and the output is drained.
            // the frame that established readiness does not itself count as a command finishing
            if eof_at.is_some() && ready && !just_ready && !prompt_tail.is_empty() {
                prompts_seen += count_occurrences(&out_buf, &prompt_tail);
            }
            let mut so = std::io::stdout();
            let _ = so.write_all(out_buf.as_bytes());
            let _ = so.flush();
            out_buf.clear();
        }

        // ---- send: when stdin is ready, send the whole chunk as one frame ----
        if stdin_ready {
            let k = unsafe {
                libc::read(
                    fd,
                    stdin_buf.as_mut_ptr() as *mut libc::c_void,
                    stdin_buf.len(),
                )
            };
            if k > 0 {
                let chunk = String::from_utf8_lossy(&stdin_buf[..k as usize]).into_owned();
                if ready {
                    lines_sent += chunk.bytes().filter(|b| *b == b'\n').count();
                    if ws.send(Message::Text(json_stdin(&chunk))).is_err() {
                        break 1;
                    }
                } else {
                    pending.push_str(&chunk); // buffer it until the shell is ready
                }
            } else if k == 0 {
                stdin_eof = true;
                if eof_at.is_none() {
                    eof_at = Some(Instant::now());
                }
            }
        }

        if WINCH.swap(false, Ordering::SeqCst) {
            send_resize(&mut ws);
        }

        // ---- flush buffered input once ready ----
        if ready && !pending.is_empty() {
            let chunk = std::mem::take(&mut pending);
            lines_sent += chunk.bytes().filter(|b| *b == b'\n').count();
            if ws.send(Message::Text(json_stdin(&chunk))).is_err() {
                break 1;
            }
        }

        // stdin at EOF, all commands sent, and each command produced a new prompt: output fully drained
        if eof_at.is_some() && pending.is_empty() && lines_sent > 0 && prompts_seen >= lines_sent {
            break 0;
        }

        // ---- wrap-up: exit on a new prompt after stdin EOF, with a 3-second fallback ----
        if let Some(t) = eof_at {
            // no pending input and no command sent: wrap up immediately
            if pending.is_empty() && lines_sent == 0 {
                break 0;
            }
            if Instant::now() > t + Duration::from_secs(3) {
                break 0; // fallback
            }
        }
        if !ready && Instant::now() > ready_deadline {
            ready = true; // send anyway even if no prompt appears, to avoid hanging
        }
    };

    if raw {
        unsafe { libc::tcsetattr(fd, libc::TCSADRAIN, &old) };
    }
    if old_flags >= 0 {
        unsafe { libc::fcntl(fd, libc::F_SETFL, old_flags) };
    }
    let _ = ws.close(None);
    let _ = ws.flush();
    rc
}

pub fn count_occurrences(hay: &str, needle: &str) -> usize {
    if needle.is_empty() {
        return 0;
    }
    hay.match_indices(needle).count()
}

fn send_resize(ws: &mut Ws) {
    let (cols, rows) = terminal_size();
    let _ = ws.send(Message::Text(format!(
        r#"{{"operation":"resize","cols":{},"rows":{}}}"#,
        cols.max(20),
        rows.max(10)
    )));
}

/// Get the underlying socket's fd so it can be added to the poll set.
fn ws_socket_fd(ws: &Ws) -> Option<libc::c_int> {
    use std::os::fd::AsRawFd;
    match ws.get_ref() {
        MaybeTlsStream::Plain(t) => Some(t.as_raw_fd()),
        MaybeTlsStream::Rustls(t) => Some(t.sock.as_raw_fd()),
        _ => None,
    }
}

pub fn terminal_size() -> (u16, u16) {
    let mut ws: libc::winsize = unsafe { std::mem::zeroed() };
    if unsafe { libc::ioctl(0, libc::TIOCGWINSZ, &mut ws) } == 0 && ws.ws_col > 0 {
        (ws.ws_col, ws.ws_row)
    } else {
        (120, 30)
    }
}

#[cfg(test)]
#[allow(non_snake_case)] // Test names spell out behavior in full words, which reads more clearly than terse names
mod tests {
    use super::*;

    #[test]
    fn strip_ansi_removes_color_and_cursor_control() {
        assert_eq!(strip_ansi("\u{1b}[31mred\u{1b}[0m"), "red");
        assert_eq!(strip_ansi("plain"), "plain");
    }

    #[test]
    fn parse_terminated_rc_extracts_platform_exit_code() {
        assert_eq!(
            parse_terminated_rc("Process terminated with exit code 7"),
            Some(7)
        );
        assert_eq!(parse_terminated_rc("no exit code here"), None);
    }

    #[test]
    fn clean_term_output_removes_envelope_residue() {
        // reproduce an observed leak: a resize envelope fragment was inserted into the middle of command output
        let raw = "md5sum: /home/jovyan/b2.bin\",\"rows\":0,\"cols: No such file or directory\n";
        let out = clean_term_output(raw, "md5sum /home/jovyan/b2.bin");
        assert!(
            !out.contains("\"rows\""),
            "envelope residue should be removed, got: {out}"
        );
    }

    #[test]
    fn clean_term_output_removes_echoed_command_and_marker_line() {
        let raw = "root@ctr:~# echo hi\necho hi $?\nhi\n__SHUHPC_RC_x=0\n";
        let out = clean_term_output(raw, "echo hi");
        assert!(out.contains("hi"), "real output should be kept: {out}");
        assert!(
            !out.contains("$?"),
            "echoed command should be removed: {out}"
        );
        assert!(
            !out.contains("__SHUHPC_RC_"),
            "marker line should be removed: {out}"
        );
    }

    #[test]
    fn clean_term_output_removes_job_notices_and_leading_blank_lines() {
        let raw = "\n\n[1] 15632\nbuild ok\n[1]+ Done ninja\n";
        let out = clean_term_output(raw, "ninja");
        assert_eq!(out, "build ok");
    }

    #[test]
    fn is_job_notice_does_not_match_normal_output() {
        assert!(!is_job_notice("[1,2] matrix"));
        assert!(!is_job_notice("error[1] occurred"));
        assert!(is_job_notice("[1] 15632"));
        assert!(is_job_notice("[1]+ Done ninja"));
    }
}
