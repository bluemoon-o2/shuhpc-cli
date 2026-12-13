//! Binary entry point: initialize logging and TLS, parse arguments, and dispatch subcommands.
//!
//! The real implementation lives in the library (see the module docs in `lib.rs`), so unit and integration tests can
//! call the library directly without spawning a process.

use std::process::ExitCode;

use clap::Parser;
use shuhpc_fuse::cli::{Cli, Command};

fn main() -> ExitCode {
    // rustls needs ring explicitly selected as the default provider
    let _ = rustls::crypto::ring::default_provider().install_default();
    env_logger::Builder::from_env(env_logger::Env::default().default_filter_or("info")).init();

    let cli = match Cli::try_parse() {
        Ok(cli) => cli,
        Err(err) => {
            // --help / --version are normal requests: print to stdout and exit 0;
            // real parse errors go to stderr with exit code 2, so scripts can tell them apart.
            return match err.kind() {
                clap::error::ErrorKind::DisplayHelp
                | clap::error::ErrorKind::DisplayVersion
                | clap::error::ErrorKind::DisplayHelpOnMissingArgumentOrSubcommand => {
                    print!("{err}");
                    ExitCode::SUCCESS
                }
                _ => {
                    eprint!("{err}");
                    ExitCode::from(2)
                }
            };
        }
    };

    match cli.command {
        Command::Exec(args) => {
            let token = match args.resolved_token() {
                Ok(t) => t,
                Err(e) => {
                    eprintln!("error: {e}");
                    return ExitCode::from(5);
                }
            };
            let code = if args.command.is_some() {
                shuhpc_fuse::exec::exec_run_command(&args, &token)
            } else {
                shuhpc_fuse::exec::exec_interactive(&args, &token)
            };
            ExitCode::from((code & 0xff) as u8)
        }
        Command::Mount(args) => {
            let config = match args.into_parts() {
                Ok(c) => c,
                Err(e) => {
                    eprintln!("error: {e}");
                    return ExitCode::from(5);
                }
            };
            if config.debug {
                println!(
                    "shuhpc-fuse mount parameters: volume={} mountpoint={:?} home={}",
                    config.volume_id, config.mountpoint, config.home_path
                );
            }
            match shuhpc_fuse::fs::mount(&config) {
                Ok(()) => ExitCode::SUCCESS,
                Err(e) => {
                    eprintln!("mount failed: {e}");
                    ExitCode::from(1)
                }
            }
        }
    }
}
