mod asf_downloader;
mod config;
mod http_api;
mod isce_runner;
mod models;
mod redis_coord;
mod shared_storage;

use crate::asf_downloader::download_pair;
use crate::config::Config;
use crate::http_api::{build_router, AppState};
use crate::isce_runner::run_isce2_job;
use crate::models::{ActiveJobInfo, JobRequest, JobStatus};
use crate::redis_coord::RedisCoord;
use crate::shared_storage::{find_existing_pair_zip, free_disk_gb, prune_slc_cache};
use chrono::Utc;
use std::path::Path;
use std::sync::Arc;
use std::time::Duration;
use tokio::sync::{watch, Mutex};
use tracing::{error, info, warn};
use tracing_subscriber::EnvFilter;

fn truncate_error(err: &str, max_len: usize) -> String {
    let char_count = err.chars().count();
    if char_count <= max_len {
        err.to_string()
    } else {
        let keep = max_len.saturating_sub(3);
        let tail: String = err.chars().skip(char_count - keep).collect();
        format!("...{}", tail)
    }
}

async fn process_single_job(
    cfg: &Config,
    redis: &RedisCoord,
    active_slot: &Arc<Mutex<Option<ActiveJobInfo>>>,
    req: &JobRequest,
) -> Result<std::path::PathBuf, anyhow::Error> {
    let out_dir = Path::new(&req.output_dir);
    if let Some(existing) = find_existing_pair_zip(out_dir, &req.pair_key) {
        info!(
            "Job {} skipped: HyP3/local ZIP already exists at {}",
            req.job_id,
            existing.display()
        );
        return Ok(existing);
    }

    // 1. Download raw SLCs concurrently
    let dl_status = JobStatus::from_request(req, "downloading", 10, "downloading_slcs");
    let _ = redis.update_job_status(&dl_status).await;
    {
        let info_val = ActiveJobInfo {
            job_id: req.job_id.clone(),
            pair_key: req.pair_key.clone(),
            stage: "downloading_slcs".to_string(),
            progress: 10,
            track: req.track,
            frame: req.frame,
            year: req.year,
            started_at: Utc::now().to_rfc3339(),
        };
        *active_slot.lock().await = Some(info_val.clone());
        let _ = redis.set_active_job(Some(&info_val)).await;
    }

    let slc_dir = cfg.slc_cache_dir();
    let (slc1_path, slc2_path) = download_pair(
        &req.granule1,
        &req.granule2,
        &slc_dir,
        &cfg.asf_username,
        &cfg.asf_password,
    )
    .await?;

    // 2. Re-verify main service is still idle right before launching RAM-heavy ISCE2
    loop {
        match redis.is_main_service_idle().await {
            Ok(check) if check.is_idle() => break,
            Ok(check) => {
                info!(
                    "Holding ISCE2 launch for {} ({}); re-checking in {}s",
                    req.job_id,
                    check.reason(),
                    cfg.poll_interval_secs
                );
                let mut wait_st =
                    JobStatus::from_request(req, "waiting_idle", 22, "waiting_main_idle");
                wait_st.updated_at = Utc::now().to_rfc3339();
                let _ = redis.update_job_status(&wait_st).await;
                tokio::time::sleep(Duration::from_secs(cfg.poll_interval_secs)).await;
            }
            Err(e) => {
                warn!("Redis idle re-check failed: {}; waiting before launch", e);
                tokio::time::sleep(Duration::from_secs(cfg.poll_interval_secs)).await;
            }
        }
    }

    // Double-check if HyP3 downloaded the product while we were waiting
    if let Some(existing) = find_existing_pair_zip(out_dir, &req.pair_key) {
        return Ok(existing);
    }

    // 3. Run ISCE2 + HyP3 packaging
    let proc_status = JobStatus::from_request(req, "processing_isce2", 25, "isce2_starting");
    let _ = redis.update_job_status(&proc_status).await;

    let zip_path = run_isce2_job(cfg, redis, req, &slc1_path, &slc2_path).await?;
    Ok(zip_path)
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    let filter = EnvFilter::try_from_default_env().unwrap_or_else(|_| EnvFilter::new("info"));
    tracing_subscriber::fmt().with_env_filter(filter).init();

    let cfg = Arc::new(Config::from_env());
    info!(
        "Starting insar-worker (threads={}, shared={}, cache={}, port={})",
        cfg.isce_threads,
        cfg.shared_base_dir.display(),
        cfg.cache_dir.display(),
        cfg.http_port
    );

    tokio::fs::create_dir_all(&cfg.shared_base_dir).await?;
    tokio::fs::create_dir_all(cfg.slc_cache_dir()).await?;
    tokio::fs::create_dir_all(cfg.orbit_cache_dir()).await?;
    tokio::fs::create_dir_all(cfg.dem_cache_dir()).await?;
    tokio::fs::create_dir_all(&cfg.work_dir).await?;

    let redis = RedisCoord::connect(&cfg.redis_url).await?;
    match redis.recover_orphaned_jobs().await {
        Ok(n) if n > 0 => info!("Recovered {} orphaned job(s) on startup", n),
        Ok(_) => {}
        Err(e) => warn!("Orphan job recovery failed: {}", e),
    }

    let (shutdown_tx, mut shutdown_rx) = watch::channel(false);
    let active_slot: Arc<Mutex<Option<ActiveJobInfo>>> = Arc::new(Mutex::new(None));

    // Background heartbeat loop (every 20s)
    let hb_redis = redis.clone();
    let hb_active = active_slot.clone();
    let mut hb_shutdown = shutdown_tx.subscribe();
    tokio::spawn(async move {
        loop {
            if let Err(e) = hb_redis.set_heartbeat().await {
                warn!("Heartbeat update error: {}", e);
            }
            if let Some(info_val) = hb_active.lock().await.clone() {
                let _ = hb_redis.set_active_job(Some(&info_val)).await;
            }
            tokio::select! {
                _ = tokio::time::sleep(Duration::from_secs(20)) => {},
                _ = hb_shutdown.changed() => break,
            }
        }
    });

    // HTTP health & control API
    let app = build_router(AppState {
        config: cfg.clone(),
        redis: redis.clone(),
    });
    let bind_addr = format!("0.0.0.0:{}", cfg.http_port);
    let listener = tokio::net::TcpListener::bind(&bind_addr).await?;
    info!("HTTP API listening on {}", bind_addr);
    let mut http_shutdown = shutdown_tx.subscribe();
    tokio::spawn(async move {
        let server = axum::serve(listener, app).with_graceful_shutdown(async move {
            let _ = http_shutdown.changed().await;
        });
        if let Err(e) = server.await {
            error!("HTTP server error: {}", e);
        }
    });

    // Ctrl+C / SIGTERM listener
    let sig_tx = shutdown_tx.clone();
    tokio::spawn(async move {
        let _ = tokio::signal::ctrl_c().await;
        info!("Shutdown signal received");
        let _ = sig_tx.send(true);
    });

    // Main sequential worker loop (concurrency = 1)
    loop {
        if *shutdown_rx.borrow() {
            break;
        }

        // Rule 1: Only work when main service is idle
        match redis.is_main_service_idle().await {
            Ok(check) if check.is_idle() => {}
            Ok(check) => {
                info!(
                    "Main service not idle ({}); sleeping {}s",
                    check.reason(),
                    cfg.poll_interval_secs
                );
                tokio::select! {
                    _ = tokio::time::sleep(Duration::from_secs(cfg.poll_interval_secs)) => {},
                    _ = shutdown_rx.changed() => break,
                }
                continue;
            }
            Err(e) => {
                warn!("Redis idle check failed: {}; retrying", e);
                tokio::select! {
                    _ = tokio::time::sleep(Duration::from_secs(cfg.poll_interval_secs)) => {},
                    _ = shutdown_rx.changed() => break,
                }
                continue;
            }
        }

        // Rule 2: Enforce free disk threshold before pulling a job
        if let Ok(free_gb) = free_disk_gb(&cfg.shared_base_dir) {
            if free_gb < cfg.min_free_disk_gb {
                let protected = redis.queued_granules().await.unwrap_or_default();
                let _ = prune_slc_cache(&cfg.slc_cache_dir(), &protected, 0.0);
                let after_gb = free_disk_gb(&cfg.shared_base_dir).unwrap_or(free_gb);
                if after_gb < cfg.min_free_disk_gb {
                    warn!(
                        "Low disk space ({:.2} GiB free < {:.2} GiB required); sleeping {}s",
                        after_gb, cfg.min_free_disk_gb, cfg.poll_interval_secs
                    );
                    tokio::select! {
                        _ = tokio::time::sleep(Duration::from_secs(cfg.poll_interval_secs)) => {},
                        _ = shutdown_rx.changed() => break,
                    }
                    continue;
                }
            }
        }

        // Rule 3: Pop 1 job
        let popped = match redis.pop_next_job().await {
            Ok(Some(item)) => item,
            Ok(None) => {
                tokio::select! {
                    _ = tokio::time::sleep(Duration::from_secs(cfg.poll_interval_secs)) => {},
                    _ = shutdown_rx.changed() => break,
                }
                continue;
            }
            Err(e) => {
                warn!("Error popping job from Redis: {}", e);
                tokio::select! {
                    _ = tokio::time::sleep(Duration::from_secs(cfg.poll_interval_secs)) => {},
                    _ = shutdown_rx.changed() => break,
                }
                continue;
            }
        };

        let (raw_item, req) = popped;
        info!(
            "Picked up job {} (track={} frame={} year={} pair={})",
            req.job_id, req.track, req.frame, req.year, req.pair_key
        );

        match process_single_job(&cfg, &redis, &active_slot, &req).await {
            Ok(zip_path) => {
                let mut st = JobStatus::from_request(&req, "succeeded", 100, "completed");
                st.output_zip = Some(zip_path.to_string_lossy().to_string());
                st.updated_at = Utc::now().to_rfc3339();
                let _ = redis.update_job_status(&st).await;
                info!("Job {} succeeded -> {}", req.job_id, zip_path.display());
            }
            Err(e) => {
                let err_msg = truncate_error(&format!("{:#}", e), 1000);
                error!("Job {} failed: {}", req.job_id, err_msg);
                let mut st = JobStatus::from_request(&req, "failed", 0, "failed");
                st.error = Some(err_msg);
                st.updated_at = Utc::now().to_rfc3339();
                let _ = redis.update_job_status(&st).await;
            }
        }

        *active_slot.lock().await = None;
        let _ = redis.set_active_job(None).await;
        let _ = redis.ack_job(&raw_item, &req.job_id).await;

        let protected = redis.queued_granules().await.unwrap_or_default();
        if let Err(e) = prune_slc_cache(&cfg.slc_cache_dir(), &protected, cfg.max_slc_cache_gb) {
            warn!("SLC cache prune warning: {}", e);
        }
    }

    let _ = redis.set_active_job(None).await;
    info!("insar-worker stopped cleanly");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::truncate_error;

    #[test]
    fn test_truncate_error_keeps_tail_and_utf8() {
        assert_eq!(truncate_error("short", 10), "short");
        let long = format!("{}TRACEBACK_END", "a".repeat(50));
        let truncated = truncate_error(&long, 16);
        assert!(truncated.starts_with("..."));
        assert!(truncated.ends_with("TRACEBACK_END"));
        assert_eq!(truncated.chars().count(), 16);
    }
}
