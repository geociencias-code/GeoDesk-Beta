use crate::config::Config;
use crate::models::{ActiveJobInfo, JobRequest, JobStatus};
use crate::redis_coord::RedisCoord;
use crate::shared_storage::find_existing_pair_zip;
use anyhow::{anyhow, Context, Result};
use chrono::Utc;
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::time::Duration;
use tokio::io::{AsyncBufReadExt, BufReader};
use tokio::process::Command;
use tracing::{error, info, warn};

struct WorkDirGuard(PathBuf);

impl Drop for WorkDirGuard {
    fn drop(&mut self) {
        if self.0.exists() {
            if let Err(e) = std::fs::remove_dir_all(&self.0) {
                warn!("Failed cleaning temporary work dir {}: {}", self.0.display(), e);
            } else {
                info!("Cleaned temporary work dir {}", self.0.display());
            }
        }
    }
}

pub fn parse_stage_line(line: &str) -> Option<(String, u8)> {
    let trimmed = line.trim();
    let rest = trimmed.strip_prefix("STAGE:")?;
    let mut parts = rest.splitn(2, ':');
    let stage = parts.next()?.trim().to_string();
    let pct = parts.next()?.trim().parse::<u8>().ok()?.min(100);
    Some((stage, pct))
}

pub async fn run_isce2_job(
    cfg: &Config,
    redis: &RedisCoord,
    req: &JobRequest,
    slc1_path: &Path,
    slc2_path: &Path,
) -> Result<PathBuf> {
    let job_work_dir = cfg.work_dir.join(&req.job_id);
    if job_work_dir.exists() {
        tokio::fs::remove_dir_all(&job_work_dir).await?;
    }
    tokio::fs::create_dir_all(&job_work_dir).await?;
    tokio::fs::create_dir_all(&req.output_dir).await?;
    tokio::fs::create_dir_all(cfg.orbit_cache_dir()).await?;
    tokio::fs::create_dir_all(cfg.dem_cache_dir()).await?;

    let _cleanup_guard = WorkDirGuard(job_work_dir.clone());

    let script_path = cfg.scripts_dir.join("run_isce2_pair.py");
    if !script_path.exists() {
        return Err(anyhow!(
            "ISCE2 runner script not found at {}",
            script_path.display()
        ));
    }

    let bbox_str = format!(
        "{},{},{},{}",
        req.bbox[0], req.bbox[1], req.bbox[2], req.bbox[3]
    );
    let threads_str = cfg.isce_threads.to_string();

    let mut cmd = Command::new(&cfg.isce_python);
    cmd.arg(&script_path)
        .arg("--slc1")
        .arg(slc1_path)
        .arg("--slc2")
        .arg(slc2_path)
        .arg("--granule1")
        .arg(&req.granule1)
        .arg("--granule2")
        .arg(&req.granule2)
        .arg("--output-dir")
        .arg(&req.output_dir)
        .arg("--work-dir")
        .arg(&job_work_dir)
        .arg("--orbit-dir")
        .arg(cfg.orbit_cache_dir())
        .arg("--dem-dir")
        .arg(cfg.dem_cache_dir())
        .arg("--bbox")
        .arg(&bbox_str)
        .arg("--looks")
        .arg(&req.looks)
        .arg("--threads")
        .arg(&threads_str)
        .env("OMP_NUM_THREADS", &threads_str)
        .env("OPENBLAS_NUM_THREADS", &threads_str)
        .env("MKL_NUM_THREADS", &threads_str)
        .env("GDAL_CACHEMAX", "512")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());

    let mut child = cmd
        .spawn()
        .with_context(|| format!("Failed spawning ISCE2 runner via {}", cfg.isce_python))?;

    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| anyhow!("Missing stdout pipe"))?;
    let stderr = child
        .stderr
        .take()
        .ok_or_else(|| anyhow!("Missing stderr pipe"))?;

    let job_id_err = req.job_id.clone();
    let stderr_task = tokio::spawn(async move {
        let mut lines = BufReader::new(stderr).lines();
        let mut tail: Vec<String> = Vec::new();
        while let Ok(Some(line)) = lines.next_line().await {
            let clean = line.rsplit('\r').next().unwrap_or(&line).trim().to_string();
            if clean.is_empty() {
                continue;
            }
            warn!("[ISCE2 stderr {}] {}", job_id_err, clean);
            if tail.len() >= 40 {
                tail.remove(0);
            }
            tail.push(clean);
        }
        tail
    });

    let redis_clone = redis.clone();
    let req_clone = req.clone();
    let stdout_task = tokio::spawn(async move {
        let mut lines = BufReader::new(stdout).lines();
        let mut discovered_zip: Option<PathBuf> = None;
        let started_at = Utc::now().to_rfc3339();
        while let Ok(Some(line)) = lines.next_line().await {
            if let Some((stage, pct)) = parse_stage_line(&line) {
                info!("[ISCE2 {}] stage={} ({}%)", req_clone.job_id, stage, pct);
                let status_str = if stage == "packaging" {
                    "packaging"
                } else {
                    "processing_isce2"
                };
                let mut st = JobStatus::from_request(&req_clone, status_str, pct, &stage);
                st.updated_at = Utc::now().to_rfc3339();
                let _ = redis_clone.update_job_status(&st).await;

                let active = ActiveJobInfo {
                    job_id: req_clone.job_id.clone(),
                    pair_key: req_clone.pair_key.clone(),
                    stage,
                    progress: pct,
                    track: req_clone.track,
                    frame: req_clone.frame,
                    year: req_clone.year,
                    started_at: started_at.clone(),
                };
                let _ = redis_clone.set_active_job(Some(&active)).await;
            } else if let Some(zip_str) = line.trim().strip_prefix("OUTPUT_ZIP:") {
                discovered_zip = Some(PathBuf::from(zip_str.trim()));
            } else {
                info!("[ISCE2 {}] {}", req_clone.job_id, line);
            }
        }
        discovered_zip
    });

    let timeout_dur = Duration::from_secs(cfg.job_timeout_secs);
    let wait_res = tokio::time::timeout(timeout_dur, child.wait()).await;

    let exit_status = match wait_res {
        Ok(res) => res.context("Failed waiting for ISCE2 process")?,
        Err(_) => {
            error!(
                "ISCE2 job {} timed out after {}s; killing subprocess",
                req.job_id, cfg.job_timeout_secs
            );
            let _ = child.kill().await;
            let _ = stdout_task.await;
            let _ = stderr_task.await;
            return Err(anyhow!(
                "ISCE2 processing timed out after {} seconds",
                cfg.job_timeout_secs
            ));
        }
    };

    let discovered_zip = stdout_task.await.unwrap_or(None);
    let stderr_tail = stderr_task.await.unwrap_or_default();

    if !exit_status.success() {
        let tail_joined = stderr_tail.join(" | ");
        return Err(anyhow!(
            "ISCE2 failed with exit code {:?}: {}",
            exit_status.code(),
            tail_joined
        ));
    }

    let final_zip = discovered_zip
        .filter(|p| p.exists())
        .or_else(|| find_existing_pair_zip(Path::new(&req.output_dir), &req.pair_key))
        .ok_or_else(|| {
            anyhow!(
                "ISCE2 exited 0 but output ZIP for {} was not found in {}",
                req.pair_key,
                req.output_dir
            )
        })?;

    Ok(final_zip)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_parse_stage_line() {
        assert_eq!(
            parse_stage_line("STAGE:orbits:30"),
            Some(("orbits".to_string(), 30))
        );
        assert_eq!(
            parse_stage_line("  STAGE:isce2_topsapp:65  "),
            Some(("isce2_topsapp".to_string(), 65))
        );
        assert_eq!(parse_stage_line("STAGE:packaging:140"), Some(("packaging".to_string(), 100)));
        assert_eq!(parse_stage_line("regular log output"), None);
    }
}
