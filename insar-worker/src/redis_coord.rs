use crate::models::{ActiveJobInfo, IdleCheck, JobRequest, JobStatus};
use anyhow::{Context, Result};
use chrono::Utc;
use redis::aio::ConnectionManager;
use redis::AsyncCommands;
use serde_json::json;
use std::collections::HashSet;
use tracing::{info, warn};

// Must match backend/utils/local_insar_bridge.py byte-for-byte
pub const MAIN_BUSY_PREFIX: &str = "geodesk:main_busy:";
pub const MAIN_CELERY_QUEUE_KEY: &str = "geodesk_heavy";
pub const QUEUE_KEY: &str = "geodesk:local_insar:queue";
pub const PROCESSING_KEY: &str = "geodesk:local_insar:processing";
pub const ENQUEUED_SET_KEY: &str = "geodesk:local_insar:enqueued";
pub const JOB_STATUS_PREFIX: &str = "geodesk:local_insar:job:";
pub const HYP3_EXHAUSTED_KEY: &str = "geodesk:hyp3_quota_exhausted";
pub const ACTIVE_JOB_KEY: &str = "geodesk:local_insar:active";
pub const WORKER_HEARTBEAT_KEY: &str = "geodesk:local_insar:worker_heartbeat";
pub const PAUSE_KEY: &str = "geodesk:pause_local_insar";

const JOB_STATUS_TTL_SECS: u64 = 7 * 86_400;
const HEARTBEAT_TTL_SECS: u64 = 60;
const ACTIVE_JOB_TTL_SECS: u64 = 120;

/// Pure decision helper determining whether `insar-worker` is permitted to run.
pub fn evaluate_idle_state(
    paused: bool,
    busy_keys: Vec<String>,
    main_queue_len: usize,
) -> IdleCheck {
    if paused {
        return IdleCheck::Paused;
    }
    if !busy_keys.is_empty() {
        return IdleCheck::MainBusy(busy_keys);
    }
    if main_queue_len > 0 {
        return IdleCheck::MainQueueNonEmpty(main_queue_len);
    }
    IdleCheck::Idle
}

#[derive(Clone)]
pub struct RedisCoord {
    conn: ConnectionManager,
}

impl RedisCoord {
    pub async fn connect(redis_url: &str) -> Result<Self> {
        let client = redis::Client::open(redis_url)
            .with_context(|| format!("Invalid Redis URL: {}", redis_url))?;
        let conn = ConnectionManager::new(client)
            .await
            .with_context(|| format!("Failed connecting to Redis at {}", redis_url))?;
        Ok(Self { conn })
    }

    async fn scan_prefix(&self, pattern: &str) -> Result<Vec<String>> {
        let mut conn = self.conn.clone();
        let mut cursor: u64 = 0;
        let mut keys = Vec::new();
        loop {
            let (next_cursor, batch): (u64, Vec<String>) = redis::cmd("SCAN")
                .arg(cursor)
                .arg("MATCH")
                .arg(pattern)
                .arg("COUNT")
                .arg(100)
                .query_async(&mut conn)
                .await?;
            keys.extend(batch);
            cursor = next_cursor;
            if cursor == 0 {
                break;
            }
        }
        Ok(keys)
    }

    pub async fn is_main_service_idle(&self) -> Result<IdleCheck> {
        let mut conn = self.conn.clone();
        let paused: bool = conn.exists(PAUSE_KEY).await?;
        let busy_keys = self.scan_prefix(&format!("{}*", MAIN_BUSY_PREFIX)).await?;
        let main_queue_len: usize = conn.llen(MAIN_CELERY_QUEUE_KEY).await?;
        Ok(evaluate_idle_state(paused, busy_keys, main_queue_len))
    }

    /// Moves any orphaned jobs left in `processing` back to the front of `queue` on startup.
    pub async fn recover_orphaned_jobs(&self) -> Result<usize> {
        let mut conn = self.conn.clone();
        let mut recovered = 0usize;
        loop {
            let item: Option<String> = redis::cmd("LMOVE")
                .arg(PROCESSING_KEY)
                .arg(QUEUE_KEY)
                .arg("RIGHT")
                .arg("LEFT")
                .query_async(&mut conn)
                .await?;
            match item {
                Some(raw) => {
                    recovered += 1;
                    if let Ok(req) = serde_json::from_str::<JobRequest>(&raw) {
                        let status = JobStatus::from_request(&req, "queued", 0, "recovered");
                        let _ = self.update_job_status(&status).await;
                        info!("Recovered orphaned job {} back to queue", req.job_id);
                    }
                }
                None => break,
            }
        }
        Ok(recovered)
    }

    pub async fn pop_next_job(&self) -> Result<Option<(String, JobRequest)>> {
        let mut conn = self.conn.clone();
        let raw: Option<String> = redis::cmd("LMOVE")
            .arg(QUEUE_KEY)
            .arg(PROCESSING_KEY)
            .arg("LEFT")
            .arg("RIGHT")
            .query_async(&mut conn)
            .await?;

        match raw {
            Some(raw_str) => {
                match serde_json::from_str::<JobRequest>(&raw_str) {
                    Ok(req) => Ok(Some((raw_str, req))),
                    Err(e) => {
                        warn!("Invalid JobRequest JSON in queue, discarding: {}", e);
                        let _: () = conn.lrem(PROCESSING_KEY, 0, &raw_str).await?;
                        Err(e).context("Invalid JobRequest JSON in Redis queue")
                    }
                }
            }
            None => Ok(None),
        }
    }

    pub async fn ack_job(&self, raw_item: &str, job_id: &str) -> Result<()> {
        let mut conn = self.conn.clone();
        let _: () = conn.lrem(PROCESSING_KEY, 0, raw_item).await?;
        let _: () = conn.srem(ENQUEUED_SET_KEY, job_id).await?;
        Ok(())
    }

    pub async fn update_job_status(&self, status: &JobStatus) -> Result<()> {
        let mut conn = self.conn.clone();
        let key = format!("{}{}", JOB_STATUS_PREFIX, status.job_id);
        let payload = serde_json::to_string(status)?;
        let _: () = conn.set_ex(key, payload, JOB_STATUS_TTL_SECS).await?;
        Ok(())
    }

    pub async fn get_job_status(&self, job_id: &str) -> Result<Option<JobStatus>> {
        let mut conn = self.conn.clone();
        let key = format!("{}{}", JOB_STATUS_PREFIX, job_id);
        let raw: Option<String> = conn.get(key).await?;
        match raw {
            Some(s) => Ok(Some(serde_json::from_str(&s)?)),
            None => Ok(None),
        }
    }

    pub async fn enqueue_manual_job(&self, req: &JobRequest) -> Result<bool> {
        let mut conn = self.conn.clone();
        let added: usize = conn.sadd(ENQUEUED_SET_KEY, &req.job_id).await?;
        let should_enqueue = if added > 0 {
            true
        } else {
            matches!(
                self.get_job_status(&req.job_id).await?,
                Some(st) if st.status == "failed"
            )
        };

        if should_enqueue {
            let status = JobStatus::from_request(req, "queued", 0, "queued");
            self.update_job_status(&status).await?;
            let payload = serde_json::to_string(req)?;
            let _: () = conn.rpush(QUEUE_KEY, payload).await?;
        }
        Ok(should_enqueue)
    }

    pub async fn set_active_job(&self, active: Option<&ActiveJobInfo>) -> Result<()> {
        let mut conn = self.conn.clone();
        match active {
            Some(info) => {
                let payload = serde_json::to_string(info)?;
                let _: () = conn.set_ex(ACTIVE_JOB_KEY, payload, ACTIVE_JOB_TTL_SECS).await?;
            }
            None => {
                let _: () = conn.del(ACTIVE_JOB_KEY).await?;
            }
        }
        Ok(())
    }

    pub async fn set_heartbeat(&self) -> Result<()> {
        let mut conn = self.conn.clone();
        let payload = json!({
            "pid": std::process::id(),
            "updated_at": Utc::now().to_rfc3339(),
        })
        .to_string();
        let _: () = conn
            .set_ex(WORKER_HEARTBEAT_KEY, payload, HEARTBEAT_TTL_SECS)
            .await?;
        Ok(())
    }

    pub async fn set_paused(&self, paused: bool) -> Result<()> {
        let mut conn = self.conn.clone();
        if paused {
            let _: () = conn.set(PAUSE_KEY, Utc::now().to_rfc3339()).await?;
        } else {
            let _: () = conn.del(PAUSE_KEY).await?;
        }
        Ok(())
    }

    pub async fn queued_granules(&self) -> Result<HashSet<String>> {
        let mut conn = self.conn.clone();
        let mut granules = HashSet::new();
        for list_key in [QUEUE_KEY, PROCESSING_KEY] {
            let items: Vec<String> = conn.lrange(list_key, 0, -1).await?;
            for raw in items {
                if let Ok(req) = serde_json::from_str::<JobRequest>(&raw) {
                    granules.insert(req.granule1);
                    granules.insert(req.granule2);
                }
            }
        }
        Ok(granules)
    }

    pub async fn get_overview(&self) -> Result<serde_json::Value> {
        let mut conn = self.conn.clone();
        let idle = self.is_main_service_idle().await?;
        let queue_len: usize = conn.llen(QUEUE_KEY).await?;
        let processing_len: usize = conn.llen(PROCESSING_KEY).await?;
        let active_raw: Option<String> = conn.get(ACTIVE_JOB_KEY).await?;
        let active_job: Option<serde_json::Value> =
            active_raw.and_then(|s| serde_json::from_str(&s).ok());
        let hyp3_exhausted: Option<String> = conn.get(HYP3_EXHAUSTED_KEY).await?;

        Ok(json!({
            "idle_state": idle.reason(),
            "is_idle": idle.is_idle(),
            "queue_len": queue_len,
            "processing_len": processing_len,
            "active_job": active_job,
            "hyp3_quota_exhausted": hyp3_exhausted,
        }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_evaluate_idle_state_precedence() {
        assert_eq!(evaluate_idle_state(false, vec![], 0), IdleCheck::Idle);
        assert_eq!(
            evaluate_idle_state(true, vec!["geodesk:main_busy:1".into()], 5),
            IdleCheck::Paused
        );
        assert_eq!(
            evaluate_idle_state(false, vec!["geodesk:main_busy:1".into()], 5),
            IdleCheck::MainBusy(vec!["geodesk:main_busy:1".into()])
        );
        assert_eq!(
            evaluate_idle_state(false, vec![], 3),
            IdleCheck::MainQueueNonEmpty(3)
        );
    }

    #[test]
    fn test_redis_key_names_match_python_bridge() {
        assert_eq!(MAIN_BUSY_PREFIX, "geodesk:main_busy:");
        assert_eq!(QUEUE_KEY, "geodesk:local_insar:queue");
        assert_eq!(PROCESSING_KEY, "geodesk:local_insar:processing");
        assert_eq!(ENQUEUED_SET_KEY, "geodesk:local_insar:enqueued");
        assert_eq!(JOB_STATUS_PREFIX, "geodesk:local_insar:job:");
        assert_eq!(HYP3_EXHAUSTED_KEY, "geodesk:hyp3_quota_exhausted");
        assert_eq!(ACTIVE_JOB_KEY, "geodesk:local_insar:active");
        assert_eq!(WORKER_HEARTBEAT_KEY, "geodesk:local_insar:worker_heartbeat");
        assert_eq!(PAUSE_KEY, "geodesk:pause_local_insar");
    }
}
