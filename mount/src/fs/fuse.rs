//! Kernel-call adaptation layer: the only place implementing `fuser::Filesystem`.
//!
//! Each method does only three things: translate the kernel's `INodeNo`/flags into internal form, call
//! `Hpc5000Fs`'s remote and state methods, and translate the result back into `reply`. The real I/O lives in
//! [`crate::fs::remote`]; state is maintained in [`crate::fs`].
//!
//! All errors are mapped to `Errno`: it is the only type the kernel understands, and a bad mapping would turn the real cause
//! into an uninformative error like EINVAL.

use std::collections::HashSet;
use std::ffi::OsStr;
use std::fs;
use std::io::{Read, Seek, SeekFrom, Write};
use std::time::SystemTime;

use fuser::{
    BsdFileFlags, Errno, FileHandle, FileType, Filesystem, FopenFlags, Generation, INodeNo,
    KernelConfig, LockOwner, OpenFlags, RenameFlags, ReplyAttr, ReplyCreate, ReplyData,
    ReplyDirectory, ReplyEmpty, ReplyEntry, ReplyOpen, ReplyWrite, Request, TimeOrNow, WriteFlags,
};

use super::Hpc5000Fs;
use crate::channel::shell::shell_quote;
use crate::path::{join_path, parent_of, split_path};

// --------------------------------------------------------------------------- //
// Filesystem trait implementation (read/write)
// --------------------------------------------------------------------------- //

impl Filesystem for Hpc5000Fs {
    fn init(&mut self, _req: &Request, _config: &mut KernelConfig) -> std::io::Result<()> {
        Ok(())
    }

    fn lookup(&self, _req: &Request, parent: INodeNo, name: &OsStr, reply: ReplyEntry) {
        let parent_path = self.path_for(parent);
        let name = name.to_string_lossy();
        let path = join_path(&parent_path, &name);
        match self.attr_for_path(&path) {
            Some(attr) => reply.entry(&self.ttl, &attr, Generation(0)),
            None => reply.error(Errno::ENOENT),
        }
    }

    fn getattr(&self, _req: &Request, ino: INodeNo, fh: Option<FileHandle>, reply: ReplyAttr) {
        let _ = fh;
        let path = self.path_for(ino);
        match self.attr_for_path(&path) {
            Some(attr) => reply.attr(&self.ttl, &attr),
            None => reply.error(Errno::ENOENT),
        }
    }

    fn open(&self, _req: &Request, _ino: INodeNo, _flags: OpenFlags, reply: ReplyOpen) {
        reply.opened(FileHandle(1), FopenFlags::empty());
    }

    fn read(
        &self,
        _req: &Request,
        ino: INodeNo,
        _fh: FileHandle,
        offset: u64,
        size: u32,
        _flags: OpenFlags,
        _lock_owner: Option<LockOwner>,
        reply: ReplyData,
    ) {
        let path = self.path_for(ino);
        match self.download(&path) {
            Ok(cache_file) => {
                let mut fh = match fs::File::open(&cache_file) {
                    Ok(f) => f,
                    Err(_) => {
                        reply.error(Errno::EIO);
                        return;
                    }
                };
                if fh.seek(SeekFrom::Start(offset)).is_err() {
                    reply.error(Errno::EIO);
                    return;
                }
                let mut buf = vec![0u8; size as usize];
                let n = fh.read(&mut buf).unwrap_or(0);
                buf.truncate(n);
                reply.data(&buf);
            }
            Err(errno) => reply.error(errno),
        }
    }

    fn opendir(&self, _req: &Request, _ino: INodeNo, _flags: OpenFlags, reply: ReplyOpen) {
        reply.opened(FileHandle(1), FopenFlags::empty());
    }

    fn readdir(
        &self,
        _req: &Request,
        ino: INodeNo,
        _fh: FileHandle,
        offset: u64,
        mut reply: ReplyDirectory,
    ) {
        let path = self.path_for(ino);
        let nodes = self.fetch_tree(&path);
        let mut entries: Vec<(u64, fuser::FileType, String)> = Vec::with_capacity(nodes.len() + 4);
        let mut seen: HashSet<String> = HashSet::new();
        entries.push((
            u64::from(INodeNo::ROOT),
            FileType::Directory,
            ".".to_string(),
        ));
        if path != "/" {
            entries.push((
                u64::from(INodeNo::ROOT),
                FileType::Directory,
                "..".to_string(),
            ));
        }
        for node in &nodes {
            let name = node.name.trim_end_matches('/').to_string();
            seen.insert(name.clone());
            let child_path = join_path(&path, &name);
            let ino = self.ino_for(&child_path);
            let kind = if node.is_dir || node.name.ends_with('/') {
                FileType::Directory
            } else {
                FileType::RegularFile
            };
            entries.push((ino, kind, name));
        }
        // Local cache overlay: newly created/unsynced files also appear in the directory
        {
            let by_path = self.by_path.lock().unwrap();
            let snapshot: Vec<(String, u64)> = by_path
                .iter()
                .map(|(p, &i)| (p.clone(), i))
                .filter(|(p, _)| parent_of(p) == path)
                .collect();
            for (p, ino) in snapshot {
                let name = split_path(&p).1;
                if seen.contains(&name) {
                    continue;
                }
                let cache = self.cache_file(&p);
                if cache.exists() {
                    let kind = if cache.is_dir() {
                        FileType::Directory
                    } else {
                        FileType::RegularFile
                    };
                    entries.push((ino, kind, name.clone()));
                    seen.insert(name);
                }
            }
        }
        for (i, (ino, kind, name)) in entries.into_iter().enumerate().skip(offset as usize) {
            if reply.add(INodeNo(ino), (i + 1) as u64, kind, &name) {
                break;
            }
        }
        reply.ok();
    }

    fn release(
        &self,
        _req: &Request,
        _ino: INodeNo,
        _fh: FileHandle,
        _flags: OpenFlags,
        _lock_owner: Option<LockOwner>,
        _flush: bool,
        reply: ReplyEmpty,
    ) {
        reply.ok();
    }

    fn flush(
        &self,
        _req: &Request,
        ino: INodeNo,
        _fh: FileHandle,
        _lock_owner: LockOwner,
        reply: ReplyEmpty,
    ) {
        let path = self.path_for(ino);
        if self.is_dirty(&path) {
            let cpath = self.container_path(&path);
            let data = fs::read(self.cache_file(&path)).unwrap_or_default();
            match self.write_file(&cpath, &data) {
                Ok(()) => {
                    self.clear_dirty(&path);
                    self.invalidate_dir_cache(&parent_of(&path));
                    reply.ok();
                }
                Err(e) => reply.error(e),
            }
        } else {
            reply.ok();
        }
    }

    fn fsync(
        &self,
        _req: &Request,
        ino: INodeNo,
        _fh: FileHandle,
        datasync: bool,
        reply: ReplyEmpty,
    ) {
        let _ = datasync;
        let path = self.path_for(ino);
        if self.is_dirty(&path) {
            // Use the same fast path as flush (direct HTTP); otherwise fsync would fall back to the ~125KB/s pty channel
            let cpath = self.container_path(&path);
            let data = fs::read(self.cache_file(&path)).unwrap_or_default();
            match self.write_file(&cpath, &data) {
                Ok(()) => {
                    self.clear_dirty(&path);
                    self.invalidate_dir_cache(&parent_of(&path));
                    reply.ok();
                }
                Err(e) => reply.error(e),
            }
        } else {
            reply.ok();
        }
    }

    fn create(
        &self,
        _req: &Request,
        parent: INodeNo,
        name: &OsStr,
        _mode: u32,
        _umask: u32,
        _flags: i32,
        reply: ReplyCreate,
    ) {
        let parent_path = self.path_for(parent);
        let name = name.to_string_lossy();
        let path = join_path(&parent_path, &name);
        if self.find_node(&parent_path, &name).is_some() {
            reply.error(Errno::EEXIST);
            return;
        }
        let cache = self.cache_file(&path);
        if let Some(p) = cache.parent() {
            fs::create_dir_all(p).ok();
        }
        if fs::write(&cache, []).is_err() {
            reply.error(Errno::EIO);
            return;
        }
        self.ino_for(&path);
        self.mark_dirty(&path);
        self.invalidate_dir_cache(&parent_path);
        match self.cache_attr(&path) {
            Some(attr) => reply.created(
                &self.ttl,
                &attr,
                Generation(0),
                FileHandle(1),
                FopenFlags::empty(),
            ),
            None => reply.error(Errno::EIO),
        }
    }

    fn write(
        &self,
        _req: &Request,
        ino: INodeNo,
        _fh: FileHandle,
        offset: u64,
        data: &[u8],
        _write_flags: WriteFlags,
        _flags: OpenFlags,
        _lock_owner: Option<LockOwner>,
        reply: ReplyWrite,
    ) {
        let path = self.path_for(ino);
        let cache = match self.download(&path) {
            Ok(c) => c,
            Err(e) => {
                reply.error(e);
                return;
            }
        };
        let mut fh = match fs::OpenOptions::new().write(true).open(&cache) {
            Ok(f) => f,
            Err(_) => {
                reply.error(Errno::EIO);
                return;
            }
        };
        if fh.seek(SeekFrom::Start(offset)).is_err() || fh.write_all(data).is_err() {
            reply.error(Errno::EIO);
            return;
        }
        self.mark_dirty(&path);
        reply.written(data.len() as u32);
    }

    fn mkdir(
        &self,
        _req: &Request,
        parent: INodeNo,
        name: &OsStr,
        _mode: u32,
        _umask: u32,
        reply: ReplyEntry,
    ) {
        let parent_path = self.path_for(parent);
        let name = name.to_string_lossy();
        let path = join_path(&parent_path, &name);
        let cpath = self.container_path(&path);
        match self.shell_exec(&format!("mkdir -p {}", shell_quote(&cpath))) {
            Ok(0) => {
                let cache = self.cache_file(&path);
                fs::create_dir_all(&cache).ok();
                self.ino_for(&path);
                self.invalidate_dir_cache(&parent_path);
                match self.cache_attr(&path) {
                    Some(attr) => reply.entry(&self.ttl, &attr, Generation(0)),
                    None => reply.error(Errno::EIO),
                }
            }
            Ok(_) => reply.error(Errno::EIO),
            Err(e) => reply.error(e),
        }
    }

    fn unlink(&self, _req: &Request, parent: INodeNo, name: &OsStr, reply: ReplyEmpty) {
        let parent_path = self.path_for(parent);
        let name = name.to_string_lossy();
        let path = join_path(&parent_path, &name);
        let cpath = self.container_path(&path);
        match self.shell_exec(&format!("rm -f {}", shell_quote(&cpath))) {
            Ok(0) => {
                let _ = fs::remove_file(self.cache_file(&path));
                self.clear_dirty(&path);
                self.invalidate_dir_cache(&parent_path);
                reply.ok();
            }
            Ok(_) => reply.error(Errno::EIO),
            Err(e) => reply.error(e),
        }
    }

    fn rmdir(&self, _req: &Request, parent: INodeNo, name: &OsStr, reply: ReplyEmpty) {
        let parent_path = self.path_for(parent);
        let name = name.to_string_lossy();
        let path = join_path(&parent_path, &name);
        let cpath = self.container_path(&path);
        match self.shell_exec(&format!("rmdir {}", shell_quote(&cpath))) {
            Ok(0) => {
                let _ = fs::remove_dir_all(self.cache_file(&path));
                self.clear_dirty(&path);
                self.invalidate_dir_cache(&parent_path);
                reply.ok();
            }
            Ok(_) => reply.error(Errno::ENOTEMPTY),
            Err(e) => reply.error(e),
        }
    }

    fn rename(
        &self,
        _req: &Request,
        parent: INodeNo,
        name: &OsStr,
        newparent: INodeNo,
        newname: &OsStr,
        _flags: RenameFlags,
        reply: ReplyEmpty,
    ) {
        let old_parent = self.path_for(parent);
        let new_parent = self.path_for(newparent);
        let name = name.to_string_lossy();
        let newname = newname.to_string_lossy();
        let old_path = join_path(&old_parent, &name);
        let new_path = join_path(&new_parent, &newname);
        let old_cpath = self.container_path(&old_path);
        let new_cpath = self.container_path(&new_path);
        match self.shell_exec(&format!(
            "mv {} {}",
            shell_quote(&old_cpath),
            shell_quote(&new_cpath)
        )) {
            Ok(0) => {
                let old_cache = self.cache_file(&old_path);
                let new_cache = self.cache_file(&new_path);
                if old_cache.exists() {
                    if let Some(p) = new_cache.parent() {
                        fs::create_dir_all(p).ok();
                    }
                    let _ = fs::rename(&old_cache, &new_cache);
                }
                let renamed_ino = { self.by_path.lock().unwrap().get(&old_path).copied() };
                if let Some(ino) = renamed_ino {
                    self.by_ino.lock().unwrap().insert(ino, new_path.clone());
                    let mut by_path = self.by_path.lock().unwrap();
                    by_path.remove(&old_path);
                    by_path.insert(new_path, ino);
                }
                self.clear_dirty(&old_path);
                self.invalidate_dir_cache(&old_parent);
                self.invalidate_dir_cache(&new_parent);
                reply.ok();
            }
            Ok(_) => reply.error(Errno::EIO),
            Err(e) => reply.error(e),
        }
    }

    fn setattr(
        &self,
        _req: &Request,
        ino: INodeNo,
        _mode: Option<u32>,
        _uid: Option<u32>,
        _gid: Option<u32>,
        size: Option<u64>,
        _atime: Option<TimeOrNow>,
        _mtime: Option<TimeOrNow>,
        _ctime: Option<SystemTime>,
        _fh: Option<FileHandle>,
        _crtime: Option<SystemTime>,
        _chgtime: Option<SystemTime>,
        _bkuptime: Option<SystemTime>,
        _flags: Option<BsdFileFlags>,
        reply: ReplyAttr,
    ) {
        let path = self.path_for(ino);
        if let Some(new_size) = size {
            let cache = match self.download(&path) {
                Ok(c) => c,
                Err(e) => {
                    reply.error(e);
                    return;
                }
            };
            match fs::OpenOptions::new().write(true).open(&cache) {
                Ok(f) => {
                    if f.set_len(new_size).is_err() {
                        reply.error(Errno::EIO);
                        return;
                    }
                }
                Err(_) => {
                    reply.error(Errno::EIO);
                    return;
                }
            }
            self.mark_dirty(&path);
        }
        match self.cache_attr(&path).or_else(|| self.attr_for_path(&path)) {
            Some(attr) => reply.attr(&self.ttl, &attr),
            None => reply.error(Errno::ENOENT),
        }
    }
}
