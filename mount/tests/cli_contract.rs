//! Integration tests: call the public API from a library consumer's perspective.
//!
//! Division of labor with the unit tests: here we verify the external contract of "command line → struct" (flag spelling,
//! field meanings, defaults). The Python side assembles command lines to this contract, so these assertions effectively
//! protect the cross-language interface — if a flag spelling is broken, Python will fail here first.

use std::path::PathBuf;

use clap::Parser;

use shuhpc_fuse::cli::{Cli, Command, TOKEN_ENV};

fn mount_argv(extra: &[&str]) -> Vec<String> {
    let mut v: Vec<String> = [
        "shuhpc-fuse",
        "mount",
        "--base",
        "https://hpc5000.shu.edu.cn",
        "--token",
        "test-token",
        "--volume",
        "4478",
        "--volume-name",
        "vol",
        "--namespace",
        "shu-ai",
        "--pod-name",
        "pod-0",
        "--container-name",
        "ctr-0",
        "--home",
        "/home/jovyan",
        "--cache",
        "/tmp/shuhpc-it-cache",
    ]
    .iter()
    .map(|s| s.to_string())
    .collect();
    v.extend(extra.iter().map(|s| s.to_string()));
    v
}

fn exec_argv(extra: &[&str]) -> Vec<String> {
    let mut v: Vec<String> = [
        "shuhpc-fuse",
        "exec",
        "--base",
        "https://hpc5000.shu.edu.cn",
        "--token",
        "test-token",
        "--namespace",
        "shu-ai",
        "--pod-name",
        "pod-0",
        "--container-name",
        "ctr-0",
    ]
    .iter()
    .map(|s| s.to_string())
    .collect();
    v.extend(extra.iter().map(|s| s.to_string()));
    v
}

#[test]
fn mount_params_map_fully_to_struct() {
    let cli = Cli::try_parse_from(mount_argv(&["/tmp/mnt"])).expect("should parse successfully");
    let config = match cli.command {
        Command::Mount(args) => args.into_parts().expect("should resolve a token"),
        _ => panic!("should be the mount subcommand"),
    };
    assert_eq!(config.base, "https://hpc5000.shu.edu.cn");
    assert_eq!(config.token, "test-token");
    assert_eq!(config.volume_id, 4478);
    assert_eq!(config.namespace, "shu-ai");
    assert_eq!(config.pod_name, "pod-0");
    assert_eq!(config.container_name, "ctr-0");
    assert_eq!(config.home_path, "/home/jovyan");
    assert_eq!(config.cache_dir, PathBuf::from("/tmp/shuhpc-it-cache"));
    assert_eq!(config.mountpoint, PathBuf::from("/tmp/mnt"));
    assert!(!config.debug);
}

#[test]
fn mountpoint_is_required_positional_arg() {
    let argv: Vec<String> = mount_argv(&[])
        .into_iter()
        .filter(|a| a != "/tmp/mnt")
        .collect();
    let err = Cli::try_parse_from(argv).expect_err("missing positional arg should fail");
    assert!(
        err.to_string().to_lowercase().contains("mountpoint"),
        "error should mention mountpoint, got: {err}"
    );
}

#[test]
fn exec_command_and_timeout_parse_correctly() {
    let cli = Cli::try_parse_from(exec_argv(&["--command", "echo hi", "--timeout", "42"]))
        .expect("should parse successfully");
    let args = match cli.command {
        Command::Exec(a) => a,
        _ => panic!("should be the exec subcommand"),
    };
    assert_eq!(args.command.as_deref(), Some("echo hi"));
    assert_eq!(args.timeout().as_secs(), 42);
}

#[test]
fn exec_enters_interactive_mode_when_no_command() {
    let cli = Cli::try_parse_from(exec_argv(&[])).expect("should parse successfully");
    let args = match cli.command {
        Command::Exec(a) => a,
        _ => panic!("should be the exec subcommand"),
    };
    assert!(args.command.is_none());
}

#[test]
fn python_style_arg_assembly_can_be_parsed() {
    // Aligned verbatim with the argv actually assembled in src/shuhpc/mount.py and terminal.py.
    // Python uses the "=" form (--volume=4478), so we verify that same form here.
    let argv: Vec<&str> = vec![
        "shuhpc-fuse",
        "mount",
        "--base=https://hpc5000.shu.edu.cn",
        "--volume=4478",
        "--volume-name=24120266-volume-gl6vihdi",
        "--namespace=shu-ai",
        "--pod-name=shu-common-x-0",
        "--container-name=shu-common-x-0",
        "--home=/home/jovyan",
        "--cache=/home/user/.shuhpc/cache/mount/4478",
        "/tmp/shuhpc-mnt",
    ];
    let cli = Cli::try_parse_from(argv).expect("Python-style argv should parse");
    let args = match cli.command {
        Command::Mount(a) => a,
        _ => panic!("should be the mount subcommand"),
    };
    assert_eq!(args.volume, 4478);
    assert_eq!(args.home, "/home/jovyan");
}

#[test]
fn token_env_var_name_is_stable_contract() {
    // Python's child_env() injects exactly this name; changing it breaks things immediately
    assert_eq!(TOKEN_ENV, "SHUHPC_TOKEN");
}

#[test]
fn subcommand_converters_reject_wrong_subcommand() {
    let cli = Cli::try_parse_from(exec_argv(&[])).expect("should parse successfully");
    assert!(cli.command.into_mount().is_err());
    let cli = Cli::try_parse_from(mount_argv(&["/tmp/mnt"])).expect("should parse successfully");
    assert!(cli.command.into_exec().is_err());
}
