use anyhow::{Context, Result};
use regex::Regex;
use std::collections::HashSet;
use std::ffi::CString;
use std::fs;
use std::os::unix::ffi::OsStrExt;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;
use std::time::{Duration, SystemTime};
use tracing::{info, warn};

fn pair_key_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"S1[ABCD]+_(\d{8}T\d{6})_(\d{8}T\d{6})_")
            .expect("valid pair key regex")
    })
}

fn granule_date_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"_(\d{8}T\d{6})_").expect("valid granule date regex"))
}

/// Extracts `{date1}_{date2}` from a HyP3-compatible ZIP filename.
pub fn extract_pair_key(filename: &str) -> Option<String> {
    let caps = pair_key_re().captures(filename)?;
    Some(format!("{}_{}", &caps[1], &caps[2]))
}

/// Extracts `{date1}_{date2}` from two ASF Sentinel-1 granule names.
pub fn pair_key_from_granules(granule1: &str, granule2: &str) -> Option<String> {
    let m1 = granule_date_re().captures(granule1)?;
    let m2 = granule_date_re().captures(granule2)?;
    Some(format!("{}_{}", &m1[1], &m2[1]))
}

/// Scans `output_dir` for any existing `.zip` matching `pair_key`.
pub fn find_existing_pair_zip(output_dir: &Path, pair_key: &str) -> Option<PathBuf> {
    let entries = fs::read_dir(output_dir).ok()?;
    for entry in entries.flatten() {
        let path = entry.path();
        if path.extension().and_then(|e| e.to_str()) != Some("zip") {
            continue;
        }
        if let Some(name) = path.file_name().and_then(|n| n.to_str()) {
            if extract_pair_key(name).as_deref() == Some(pair_key) {
                return Some(path);
            }
        }
    }
    None
}

/// Returns available disk space in GiB for `path` (or its closest existing ancestor).
pub fn free_disk_gb(path: &Path) -> Result<f64> {
    let mut probe = path.to_path_buf();
    while !probe.exists() {
        if !probe.pop() {
            probe = PathBuf::from("/");
            break;
        }
    }

    let c_path = CString::new(probe.as_os_str().as_bytes())
        .with_context(|| format!("Invalid path bytes for statvfs: {}", probe.display()))?;

    let mut stat: libc::statvfs = unsafe { std::mem::zeroed() };
    let rc = unsafe { libc::statvfs(c_path.as_ptr(), &mut stat) };
    if rc != 0 {
        return Err(std::io::Error::last_os_error())
            .with_context(|| format!("statvfs failed for {}", probe.display()));
    }

    let bytes_free = (stat.f_bavail as u128) * (stat.f_frsize as u128);
    Ok(bytes_free as f64 / (1024.0 * 1024.0 * 1024.0))
}

/// Prunes stale `.part` downloads and oldest unreferenced SLC `.zip` files
/// from `slc_cache_dir` until total size is <= `max_cache_gb`.
pub fn prune_slc_cache(
    slc_cache_dir: &Path,
    protected_granules: &HashSet<String>,
    max_cache_gb: f64,
) -> Result<usize> {
    if !slc_cache_dir.exists() {
        return Ok(0);
    }

    let now = SystemTime::now();
    let stale_part_age = Duration::from_secs(24 * 3600);
    let mut zip_entries: Vec<(PathBuf, u64, SystemTime, String)> = Vec::new();
    let mut total_bytes: u64 = 0;

    for entry in fs::read_dir(slc_cache_dir)? {
        let entry = match entry {
            Ok(e) => e,
            Err(_) => continue,
        };
        let path = entry.path();
        if !path.is_file() {
            continue;
        }
        let meta = match entry.metadata() {
            Ok(m) => m,
            Err(_) => continue,
        };
        let modified = meta.modified().unwrap_or(SystemTime::UNIX_EPOCH);
        let name = path
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("")
            .to_string();

        if name.ends_with(".zip.part") {
            if let Ok(age) = now.duration_since(modified) {
                if age > stale_part_age {
                    if let Err(e) = fs::remove_file(&path) {
                        warn!("Failed removing stale partial file {}: {}", path.display(), e);
                    }
                }
            }
            continue;
        }

        if name.ends_with(".zip") {
            let granule = name.trim_end_matches(".zip").to_string();
            let size = meta.len();
            total_bytes = total_bytes.saturating_add(size);
            zip_entries.push((path, size, modified, granule));
        }
    }

    let max_bytes = (max_cache_gb * 1024.0 * 1024.0 * 1024.0) as u64;
    if total_bytes <= max_bytes {
        return Ok(0);
    }

    // Sort oldest first
    zip_entries.sort_by_key(|(_, _, mtime, _)| *mtime);

    let mut removed = 0usize;
    for (path, size, _, granule) in zip_entries {
        if total_bytes <= max_bytes {
            break;
        }
        if protected_granules.contains(&granule) {
            continue;
        }
        match fs::remove_file(&path) {
            Ok(_) => {
                total_bytes = total_bytes.saturating_sub(size);
                removed += 1;
                info!(
                    "Pruned cached SLC {} ({:.2} GiB)",
                    path.display(),
                    size as f64 / (1024.0 * 1024.0 * 1024.0)
                );
            }
            Err(e) => {
                warn!("Failed removing cached SLC {}: {}", path.display(), e);
            }
        }
    }

    Ok(removed)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;
    use tempfile::tempdir;

    #[test]
    fn test_extract_pair_key_s1a_s1b_s1c_s1d() {
        assert_eq!(
            extract_pair_key("S1AA_20260108T114631_20260201T114630_VVP024_INT80_G_ueF_043C.zip"),
            Some("20260108T114631_20260201T114630".to_string())
        );
        assert_eq!(
            extract_pair_key("S1AC_20260301T114631_20260313T114630_VVP012_INT80_G_ueF_ABCD.zip"),
            Some("20260301T114631_20260313T114630".to_string())
        );
        assert_eq!(
            extract_pair_key("S1DD_20260819T114548_20260831T114549_VVP012_INT80_G_ueF_9ABC.zip"),
            Some("20260819T114548_20260831T114549".to_string())
        );
        assert_eq!(
            extract_pair_key("S1AD_20260508T114628_20260819T114548_VVP103_INT80_G_ueF_1234.zip"),
            Some("20260508T114628_20260819T114548".to_string())
        );
        assert_eq!(extract_pair_key("unrelated.zip"), None);
    }

    #[test]
    fn test_pair_key_from_granules() {
        let g1 = "S1A_IW_SLC__1SDV_20260108T114631_20260108T114655_062675_07DBAF_4AB2";
        let g2 = "S1A_IW_SLC__1SDV_20260201T114630_20260201T114653_063025_07E8AD_9E9C";
        assert_eq!(
            pair_key_from_granules(g1, g2),
            Some("20260108T114631_20260201T114630".to_string())
        );
    }

    #[test]
    fn test_find_existing_pair_zip() {
        let dir = tempdir().unwrap();
        let target = dir
            .path()
            .join("S1AA_20260108T114631_20260201T114630_VVP024_INT80_G_ueF_043C.zip");
        fs::write(&target, b"PK\x03\x04").unwrap();

        let found = find_existing_pair_zip(dir.path(), "20260108T114631_20260201T114630");
        assert_eq!(found, Some(target));
        assert_eq!(
            find_existing_pair_zip(dir.path(), "20260201T114630_20260213T114629"),
            None
        );
    }

    #[test]
    fn test_free_disk_gb_positive() {
        let gb = free_disk_gb(Path::new("/tmp/nonexistent_subdir_probe")).unwrap();
        assert!(gb > 0.0);
    }

    #[test]
    fn test_prune_slc_cache_respects_protected() {
        let dir = tempdir().unwrap();
        let protected_file = dir.path().join("GRANULE_KEEP.zip");
        let old_file = dir.path().join("GRANULE_OLD.zip");

        {
            let mut f = fs::File::create(&protected_file).unwrap();
            f.write_all(&vec![0u8; 4096]).unwrap();
        }
        std::thread::sleep(Duration::from_millis(20));
        {
            let mut f = fs::File::create(&old_file).unwrap();
            f.write_all(&vec![0u8; 4096]).unwrap();
        }

        let mut protected = HashSet::new();
        protected.insert("GRANULE_KEEP".to_string());

        // Set tiny max cache (1 byte equivalent) so it deletes all unprotected zips
        let removed = prune_slc_cache(dir.path(), &protected, 1e-9).unwrap();
        assert_eq!(removed, 1);
        assert!(protected_file.exists());
        assert!(!old_file.exists());
    }
}
