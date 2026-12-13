//! FUSE mounting and container terminal for shuhpc data volumes.
//!
//! Architecture layers:
//!
//! - [`cli`]: command-line argument model and parsing (mount / exec subcommands)
//! - [`channel`]: the two channels for communicating with the platform — webshell (terminal) and HTTP (direct file transfer)
//! - [`fs`]: the FUSE filesystem implementation. `fs::remote` handles remote I/O; `fs::fuse` only adapts kernel calls
//! - [`exec`]: the terminal session and output cleanup for the `exec` subcommand
//! - [`path`]: mapping rules between FUSE paths and container paths
//! - [`models`]: data models for the platform's file-tree API
//! - [`tui`]: terminal front end for the usage interactive view (crossterm raw mode / mouse capture)
//!
//! The binary entry point is in `main.rs`; it only parses arguments and dispatches.

pub mod channel;
pub mod cli;
pub mod exec;
pub mod fs;
pub mod models;
pub mod path;
pub mod tui;

pub use cli::{Cli, Command, ExecArgs, MountArgs, MountConfig, parse_args};
