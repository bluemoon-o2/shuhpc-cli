//! `shuhpc-tui` entry point: terminal front end for the interactive usage view.
//!
//! Invoked by `shuhpc usage` under a TTY: the report JSON arrives on stdin, and this process owns the terminal.
//! `--refresh` passes the argv for refetching (a JSON array), executed when `r` is pressed.
//!
//! ```text
//! shuhpc usage --json --days 365 | shuhpc-tui --refresh '["shuhpc","usage","--json","--days","365"]'
//! ```
//!
//! Exit codes: 0 normal (user pressed q/Esc/Ctrl-C), 2 bad arguments, 3 report JSON parse failure,
//! 4 terminal initialization failure (the caller falls back to static output).

use std::io::Read;
use std::process::ExitCode;

use clap::Parser;
use shuhpc_fuse::tui::{self, model::Report};

#[derive(Debug, Parser)]
#[command(
    name = "shuhpc-tui",
    about = "Terminal front end for the interactive usage view (invoked by shuhpc usage)",
    version
)]
struct Args {
    /// Command to refetch data, as a JSON array. Executed on `r`, with the report JSON read from stdout.
    #[arg(long, value_name = "JSON_ARGV")]
    refresh: Option<String>,
}

fn main() -> ExitCode {
    let args = match Args::try_parse() {
        Ok(a) => a,
        Err(e) => {
            // --help goes to stdout with exit code 0; bad arguments go to stderr with exit code 2
            let code = if matches!(
                e.kind(),
                clap::error::ErrorKind::DisplayHelp
                    | clap::error::ErrorKind::DisplayVersion
                    | clap::error::ErrorKind::DisplayHelpOnMissingArgumentOrSubcommand
            ) {
                print!("{e}");
                0
            } else {
                eprint!("{e}");
                2
            };
            return ExitCode::from(code);
        }
    };

    let refresh = match args.refresh.as_deref() {
        None => None,
        Some(s) => match serde_json::from_str::<Vec<String>>(s) {
            Ok(v) if !v.is_empty() => Some(v),
            Ok(_) => {
                eprintln!("--refresh is an empty array");
                return ExitCode::from(2);
            }
            Err(e) => {
                eprintln!("--refresh is not a valid JSON array: {e}");
                return ExitCode::from(2);
            }
        },
    };

    let mut buf = String::new();
    if let Err(e) = std::io::stdin().read_to_string(&mut buf) {
        eprintln!("Failed to read report: {e}");
        return ExitCode::from(3);
    }
    let report: Report = match serde_json::from_str(buf.trim()) {
        Ok(r) => r,
        Err(e) => {
            eprintln!("Failed to parse report JSON: {e}");
            return ExitCode::from(3);
        }
    };

    match tui::run(report, refresh) {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("Terminal initialization failed: {e}");
            ExitCode::from(4)
        }
    }
}
