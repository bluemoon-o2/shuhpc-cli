//! Interactive usage view: terminal front end.
//!
//! All interaction lives in this layer (crossterm raw mode / alternate screen / mouse capture); rendering and state are in
//! [`app`] / [`render`]. Python only fetches data: it feeds the output of `shuhpc usage --json` from
//! stdin, and reruns the same command when `r` is pressed.
//!
//! Protocol:
//!
//! - Start: `shuhpc-tui [--refresh '<json argv>']`, with the full report JSON on stdin.
//! - `r`: run the argv given by `--refresh`, read stdout, and reparse; on failure, show the reason in the header.
//!
//! Mouse events use crossterm's reported coordinates directly, the same 0-based system as the hitboxes registered at render time.

pub mod app;
pub mod model;
pub mod render;

use std::io::{self, Write};
use std::process::Command;

use crossterm::cursor::{Hide, MoveTo, Show};
use crossterm::event::{
    self, DisableMouseCapture, EnableMouseCapture, Event as CtEvent, KeyCode, KeyEvent,
    KeyEventKind, KeyModifiers, MouseEventKind,
};
use crossterm::terminal::{self, EnterAlternateScreen, LeaveAlternateScreen};
use crossterm::{cursor, execute, queue};

use app::App;
use model::Report;

/// Enter terminal mode; automatically restore on exit (normal, panic, or error).
///
/// Restoration lives in `Drop` rather than being hand-written at each return point: missing one would leave the user's terminal in raw mode,
/// recoverable only with `reset`.
struct TerminalGuard;

impl TerminalGuard {
    fn enter() -> io::Result<TerminalGuard> {
        terminal::enable_raw_mode()?;
        let mut out = io::stdout();
        if let Err(e) = execute!(out, EnterAlternateScreen, Hide, EnableMouseCapture) {
            let _ = terminal::disable_raw_mode();
            return Err(e);
        }
        Ok(TerminalGuard)
    }
}

impl Drop for TerminalGuard {
    fn drop(&mut self) {
        let mut out = io::stdout();
        let _ = execute!(out, DisableMouseCapture, Show, LeaveAlternateScreen);
        let _ = terminal::disable_raw_mode();
        let _ = out.flush();
    }
}

/// Run the UI. `Err` means we couldn't even enter terminal mode; the caller (Python) falls back to static output.
pub fn run(report: Report, refresh: Option<Vec<String>>) -> io::Result<()> {
    let (cols, rows) = terminal::size().unwrap_or((100, 40));
    let mut app = App::new(report, cols as usize, rows as usize);
    let _guard = TerminalGuard::enter()?;

    let mut dirty = true;
    loop {
        if dirty {
            paint(&app)?;
            dirty = false;
        }
        let frame = app.frame();
        match event::read()? {
            CtEvent::Key(key) => {
                if key.kind == KeyEventKind::Release {
                    continue;
                }
                dirty = true;
                if handle_key(&mut app, key) {
                    break;
                }
            }
            CtEvent::Mouse(m) => {
                dirty = true;
                match m.kind {
                    MouseEventKind::Down(MouseButton::Left) => {
                        app.on_click(&frame, m.column as usize, m.row as usize);
                    }
                    MouseEventKind::ScrollUp => app.on_wheel(-1),
                    MouseEventKind::ScrollDown => app.on_wheel(1),
                    _ => {}
                }
            }
            CtEvent::Resize(cols, rows) => {
                app.set_size(cols as usize, rows as usize);
                dirty = true;
            }
            _ => {}
        }

        if app.want_refresh {
            dirty = true;
            if let Some(argv) = &refresh {
                match refetch(argv) {
                    Ok(report) => app.refresh(report),
                    Err(e) => app.fail_refresh(e),
                }
            } else {
                app.clear_refresh();
                app.notice = Some("No refresh command provided".into());
            }
        }
    }
    Ok(())
}

use crossterm::event::MouseButton;

fn handle_key(app: &mut App, key: KeyEvent) -> bool {
    let code = match key.code {
        // In raw mode Ctrl-C is a key, not a signal; pass it to the state machine as quit
        KeyCode::Char('c') if key.modifiers.contains(KeyModifiers::CONTROL) => "ctrl+c".to_string(),
        KeyCode::Char(c) => c.to_string(),
        KeyCode::Up => "up".into(),
        KeyCode::Down => "down".into(),
        KeyCode::Left => "left".into(),
        KeyCode::Right => "right".into(),
        KeyCode::Tab => "tab".into(),
        KeyCode::BackTab => "backtab".into(),
        KeyCode::Esc => "esc".into(),
        KeyCode::Enter => "enter".into(),
        KeyCode::Home => "home".into(),
        KeyCode::End => "end".into(),
        KeyCode::PageUp => "pageup".into(),
        KeyCode::PageDown => "pagedown".into(),
        KeyCode::Delete => "delete".into(),
        KeyCode::Backspace => "backspace".into(),
        KeyCode::Insert => "insert".into(),
        _ => return false,
    };
    app.on_key(&code)
}

/// Rerun the fetch command and read JSON from stdout.
fn refetch(argv: &[String]) -> Result<Report, String> {
    if argv.is_empty() {
        return Err("Refresh command is empty".into());
    }
    let out = Command::new(&argv[0])
        .args(&argv[1..])
        .stdin(std::process::Stdio::null())
        .output()
        .map_err(|e| format!("{}: {e}", argv[0]))?;
    if !out.status.success() {
        return Err(format!("exit code {}", out.status.code().unwrap_or(-1)));
    }
    let text = String::from_utf8_lossy(&out.stdout);
    serde_json::from_str(text.trim()).map_err(|e| format!("JSON parse failed: {e}"))
}

/// Paint one frame: move to the top-left, overwrite line by line clearing to end of line, then clear leftover rows below.
///
/// Don't use `Clear(All)` for a full-screen clear: the per-frame flicker is especially obvious on the heatmap.
fn paint(app: &App) -> io::Result<()> {
    let mut out = io::stdout();
    queue!(out, MoveTo(0, 0))?;
    for (i, line) in app.frame().lines.iter().enumerate() {
        if i > 0 {
            queue!(out, cursor::MoveToNextLine(1))?;
        }
        queue!(
            out,
            crossterm::style::Print(line),
            crossterm::style::Print("\x1b[K")
        )?;
    }
    queue!(
        out,
        crossterm::terminal::Clear(crossterm::terminal::ClearType::FromCursorDown)
    )?;
    out.flush()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tui::render::display_width;

    #[test]
    fn key_name_mapping_covers_common_keys() {
        let mut app = App::new(sample(), 80, 24);
        assert!(handle_key(
            &mut app,
            k(KeyCode::Char('q'), KeyModifiers::NONE)
        ));
        assert!(handle_key(
            &mut app,
            k(KeyCode::Char('c'), KeyModifiers::CONTROL)
        ));
        assert!(handle_key(&mut app, k(KeyCode::Esc, KeyModifiers::NONE)));
        assert!(!handle_key(
            &mut app,
            k(KeyCode::Char('d'), KeyModifiers::NONE)
        ));
    }

    #[test]
    fn missing_refresh_command_shows_notice() {
        let mut app = App::new(sample(), 80, 24);
        app.on_key("r");
        assert!(app.want_refresh);
        app.clear_refresh();
        app.notice = Some("No refresh command provided".into());
        assert!(
            app.frame()
                .lines
                .join("\n")
                .contains("No refresh command provided")
        );
    }

    fn k(code: KeyCode, m: KeyModifiers) -> KeyEvent {
        KeyEvent::new(code, m)
    }

    fn sample() -> Report {
        serde_json::from_str(include_str!("fixtures/usage.json")).unwrap()
    }

    #[test]
    fn empty_refresh_command_errors_instead_of_panicking() {
        let err = refetch(&[]).unwrap_err();
        assert!(err.contains("empty"));
    }

    #[test]
    fn failed_refresh_command_includes_exit_code() {
        let argv = vec!["false".to_string()];
        let err = refetch(&argv).unwrap_err();
        assert!(err.contains("exit code"), "{err}");
    }

    #[test]
    fn widths_still_correct_after_full_color() {
        // Headers, chips, and the heatmap all carry escape sequences; after truncating to N columns the visible width must be <= N
        let app = App::new(sample(), 100, 40);
        for line in app.frame().lines {
            assert!(
                display_width(&render::truncate(&line, 60)) <= 60,
                "{line:?}"
            );
        }
    }
}
