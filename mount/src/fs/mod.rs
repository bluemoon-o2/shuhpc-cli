//! The FUSE filesystem: state, path/inode mapping, local caching, and attribute computation.
//!
//! Division of responsibilities:
//! - This module (`fs`): `Hpc5000Fs`'s state and core methods that do not depend on the FUSE trait
//! - [`fs::remote`]: remote I/O (directory listing, downloads, HTTP uploads, pty fallback writes)
//! - [`fs::fuse`]: the only place implementing `fuser::Filesystem`, adapting kernel-call arguments
//!
//! Design constraint: the kernel may call back from multiple threads, so all shared state is behind Mutexes; inode/path
//! mapping is bidirectional, and `path_for`/`ino_for` must be inverses of each other.

use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::PathBuf;
use std::sync::Mutex;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, SystemTime};

use fuser::{FileAttr, FileType, INodeNo};

use crate::channel::FIREFOX_UA;
use crate::cli::MountConfig;
use crate::models::FileNode;
use crate::path::split_path;

/// The inode number of the root directory; FUSE convention fixes it at 1.
pub const ROOT_INO: u64 = 1;

// --------------------------------------------------------------------------- //
// Filesystem
// --------------------------------------------------------------------------- //

#[derive(Debug)]
pub struct Hpc5000Fs {
    pub(crate) client: reqwest::blocking::Client,
    pub(crate) base: String,
    pub(crate) token: String,
    pub(crate) namespace: String,
    pub(crate) pod_name: String,
    pub(crate) container_name: String,
    pub(crate) home_path: String,
    pub(crate) cache_dir: PathBuf,
    pub(crate) by_ino: Mutex<HashMap<u64, String>>,
    pub(crate) by_path: Mutex<HashMap<String, u64>>,
    pub(crate) next_ino: AtomicU64,
    pub(crate) dir_cache: Mutex<HashMap<String, (SystemTime, Vec<FileNode>)>>,
    pub(crate) dirty: Mutex<HashSet<u64>>,
    pub(crate) ttl: Duration,
}

impl Hpc5000Fs {
    pub(crate) fn new(args: &MountConfig) -> Result<Self, Box<dyn std::error::Error>> {
        let client = reqwest::blocking::Client::builder()
            .user_agent(FIREFOX_UA)
            .timeout(Duration::from_secs(60))
            .build()?;
        let fs = Self {
            client,
            base: args.base.clone(),
            token: args.token.clone(),
            namespace: args.namespace.clone(),
            pod_name: args.pod_name.clone(),
            container_name: args.container_name.clone(),
            home_path: args.home_path.clone(),
            cache_dir: args.cache_dir.clone(),
            by_ino: Mutex::new(HashMap::new()),
            by_path: Mutex::new(HashMap::new()),
            next_ino: AtomicU64::new(ROOT_INO + 1),
            dir_cache: Mutex::new(HashMap::new()),
            dirty: Mutex::new(HashSet::new()),
            ttl: Duration::from_secs(30),
        };
        fs.register_ino(ROOT_INO, "/");
        Ok(fs)
    }

    // ---- Path mapping ----
    pub(crate) fn container_path(&self, fuse_path: &str) -> String {
        if fuse_path == "/" {
            self.home_path.clone()
        } else {
            format!("{}{}", self.home_path, fuse_path)
        }
    }

    pub(crate) fn register_ino(&self, ino: u64, path: &str) {
        self.by_ino.lock().unwrap().insert(ino, path.to_string());
        self.by_path.lock().unwrap().insert(path.to_string(), ino);
    }

    pub(crate) fn ino_for(&self, path: &str) -> u64 {
        {
            let by_path = self.by_path.lock().unwrap();
            if let Some(&ino) = by_path.get(path) {
                return ino;
            }
        }
        let ino = self.next_ino.fetch_add(1, Ordering::Relaxed);
        self.register_ino(ino, path);
        ino
    }

    pub(crate) fn path_for(&self, ino: INodeNo) -> String {
        self.by_ino
            .lock()
            .unwrap()
            .get(&u64::from(ino))
            .cloned()
            .unwrap_or_else(|| "/".to_string())
    }

    // ---- Dirty flag ----
    pub(crate) fn mark_dirty(&self, path: &str) {
        let ino = { self.by_path.lock().unwrap().get(path).copied() };
        if let Some(ino) = ino {
            self.dirty.lock().unwrap().insert(ino);
        }
    }

    pub(crate) fn is_dirty(&self, path: &str) -> bool {
        match self.by_path.lock().unwrap().get(path).copied() {
            Some(ino) => self.dirty.lock().unwrap().contains(&ino),
            None => false,
        }
    }

    pub(crate) fn clear_dirty(&self, path: &str) {
        let ino = { self.by_path.lock().unwrap().get(path).copied() };
        if let Some(ino) = ino {
            self.dirty.lock().unwrap().remove(&ino);
        }
    }

    pub(crate) fn invalidate_dir_cache(&self, parent_path: &str) {
        self.dir_cache.lock().unwrap().remove(parent_path);
    }

    // ---- HTTP backend ----
    pub(crate) fn auth_header(&self) -> String {
        self.token.clone()
    }

    pub(crate) fn cache_file(&self, path: &str) -> PathBuf {
        let key = path.trim_start_matches('/').replace('/', "__");
        if key.is_empty() {
            self.cache_dir.join("root")
        } else {
            self.cache_dir.join(key)
        }
    }

    pub(crate) fn attr_for(&self, path: &str, node: &FileNode) -> FileAttr {
        let is_dir = node.is_dir || node.name.ends_with('/');
        let size = if is_dir { 4096 } else { node.size.unwrap_or(0) };
        let ino = self.ino_for(path);
        let now = SystemTime::now();
        FileAttr {
            ino: INodeNo(ino),
            size,
            blocks: size.div_ceil(512),
            atime: now,
            mtime: now,
            ctime: now,
            crtime: now,
            kind: if is_dir {
                FileType::Directory
            } else {
                FileType::RegularFile
            },
            perm: if is_dir { 0o755 } else { 0o644 },
            nlink: 1,
            uid: unsafe { libc::getuid() },
            gid: unsafe { libc::getgid() },
            rdev: 0,
            blksize: 4096,
            flags: 0,
        }
    }

    pub(crate) fn cache_attr(&self, path: &str) -> Option<FileAttr> {
        let cache = self.cache_file(path);
        let meta = fs::metadata(&cache).ok()?;
        let ino = self.ino_for(path);
        let now = SystemTime::now();
        let is_dir = meta.is_dir();
        let size = if is_dir { 4096 } else { meta.len() };
        Some(FileAttr {
            ino: INodeNo(ino),
            size,
            blocks: size.div_ceil(512),
            atime: now,
            mtime: now,
            ctime: now,
            crtime: now,
            kind: if is_dir {
                FileType::Directory
            } else {
                FileType::RegularFile
            },
            perm: if is_dir { 0o755 } else { 0o644 },
            nlink: 1,
            uid: unsafe { libc::getuid() },
            gid: unsafe { libc::getgid() },
            rdev: 0,
            blksize: 4096,
            flags: 0,
        })
    }

    pub(crate) fn attr_for_path(&self, path: &str) -> Option<FileAttr> {
        if path == "/" {
            return Some(self.root_attr());
        }
        let (parent, name) = split_path(path);
        if let Some(node) = self.find_node(&parent, &name) {
            return Some(self.attr_for(path, &node));
        }
        self.cache_attr(path)
    }

    pub(crate) fn root_attr(&self) -> FileAttr {
        let now = SystemTime::now();
        FileAttr {
            ino: INodeNo::ROOT,
            size: 4096,
            blocks: 8,
            atime: now,
            mtime: now,
            ctime: now,
            crtime: now,
            kind: FileType::Directory,
            perm: 0o755,
            nlink: 1,
            uid: unsafe { libc::getuid() },
            gid: unsafe { libc::getgid() },
            rdev: 0,
            blksize: 4096,
            flags: 0,
        }
    }
}

pub mod fuse;
pub mod remote;

/// Mount entry point: build the filesystem and hand it to the kernel.
pub fn mount(args: &MountConfig) -> Result<(), Box<dyn std::error::Error>> {
    let fs = Hpc5000Fs::new(args)?;
    let mountpoint = args.mountpoint.clone();

    let mut config = fuser::Config::default();
    config.mount_options = vec![
        fuser::MountOption::FSName(format!("shuhpc:{}", args.volume_name)),
        fuser::MountOption::Subtype("shuhpc".to_string()),
        fuser::MountOption::DefaultPermissions,
    ];
    // The platform's webshell channel is serial: multiple threads would interleave output, so we pin it to one thread.
    config.n_threads = Some(1);

    log::info!("Mounting: volume={} -> {:?}", args.volume_id, mountpoint);
    fuser::mount(fs, &mountpoint, &config)?;
    Ok(())
}

#[cfg(test)]
#[allow(non_snake_case)] // Test names spell out behavior in full words, which reads more clearly than terse names
mod tests {
    use super::*;

    /// For tests: build a minimal instance that does not touch the network.
    fn test_fs() -> Hpc5000Fs {
        Hpc5000Fs {
            client: reqwest::blocking::Client::new(),
            base: "https://x".into(),
            token: "t".into(),
            namespace: "ns".into(),
            pod_name: "p".into(),
            container_name: "c".into(),
            home_path: "/home/jovyan".into(),
            cache_dir: PathBuf::from("/tmp/shuhpc-test-cache"),
            by_ino: Mutex::new(HashMap::new()),
            by_path: Mutex::new(HashMap::new()),
            next_ino: AtomicU64::new(2),
            dir_cache: Mutex::new(HashMap::new()),
            dirty: Mutex::new(HashSet::new()),
            ttl: Duration::from_secs(2),
        }
    }

    #[test]
    fn path_mapping_root_maps_to_home() {
        let fs = test_fs();
        assert_eq!(fs.container_path("/"), "/home/jovyan");
        assert_eq!(fs.container_path("/a/b.txt"), "/home/jovyan/a/b.txt");
    }
    #[test]
    fn inode_bidirectional_mapping_is_stable() {
        let fs = test_fs();
        fs.register_ino(ROOT_INO, "/");
        let ino = fs.ino_for("/x/y.txt");
        assert_eq!(
            fs.ino_for("/x/y.txt"),
            ino,
            "the same path should reuse its inode"
        );
        assert_eq!(fs.path_for(INodeNo(ino)), "/x/y.txt");
        assert_eq!(fs.path_for(INodeNo(1)), "/");
    }
    #[test]
    fn dirty_flag_can_be_set_and_cleared() {
        let fs = test_fs();
        let ino = fs.ino_for("/dirty.txt");
        assert!(!fs.is_dirty("/dirty.txt"));
        fs.mark_dirty("/dirty.txt");
        assert!(fs.is_dirty("/dirty.txt"));
        fs.clear_dirty("/dirty.txt");
        assert!(!fs.is_dirty("/dirty.txt"));
        assert_eq!(ino, 2);
    }
}
