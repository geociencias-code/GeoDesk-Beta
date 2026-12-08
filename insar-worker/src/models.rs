use chrono::Utc;
use serde::{Deserialize, Serialize};

fn default_looks() -> String {
    "20x4".to_string()
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct JobRequest {
    pub job_id: String,
    pub track: i32,
    pub frame: i32,
    pub year: i32,
    pub granule1: String,
    pub granule2: String,
    pub pair_key: String,
    #[serde(default = "default_looks")]
    pub looks: String,
    pub bbox: [f64; 4],
    pub output_dir: String,
    #[serde(default)]
    pub enqueued_at: Option<String>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct ManualJobInput {
    pub granule1: String,
    pub granule2: String,
    pub track: i32,
    pub frame: i32,
    pub year: i32,
    pub looks: Option<String>,
    pub bbox: Option<[f64; 4]>,
    pub output_dir: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct JobStatus {
    pub job_id: String,
    pub status: String,
    pub progress: u8,
    pub stage: String,
    pub pair_key: String,
    pub granule1: String,
    pub granule2: String,
    pub track: i32,
    pub frame: i32,
    pub year: i32,
    #[serde(default)]
    pub output_zip: Option<String>,
    #[serde(default)]
    pub error: Option<String>,
    pub updated_at: String,
}

impl JobStatus {
    pub fn from_request(req: &JobRequest, status: &str, progress: u8, stage: &str) -> Self {
        Self {
            job_id: req.job_id.clone(),
            status: status.to_string(),
            progress,
            stage: stage.to_string(),
            pair_key: req.pair_key.clone(),
            granule1: req.granule1.clone(),
            granule2: req.granule2.clone(),
            track: req.track,
            frame: req.frame,
            year: req.year,
            output_zip: None,
            error: None,
            updated_at: Utc::now().to_rfc3339(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ActiveJobInfo {
    pub job_id: String,
    pub pair_key: String,
    pub stage: String,
    pub progress: u8,
    pub track: i32,
    pub frame: i32,
    pub year: i32,
    pub started_at: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum IdleCheck {
    Idle,
    Paused,
    MainBusy(Vec<String>),
    MainQueueNonEmpty(usize),
}

impl IdleCheck {
    pub fn is_idle(&self) -> bool {
        matches!(self, IdleCheck::Idle)
    }

    pub fn reason(&self) -> String {
        match self {
            IdleCheck::Idle => "idle".to_string(),
            IdleCheck::Paused => "paused via geodesk:pause_local_insar".to_string(),
            IdleCheck::MainBusy(keys) => format!("main service busy ({} lock keys)", keys.len()),
            IdleCheck::MainQueueNonEmpty(n) => {
                format!("main queue geodesk_heavy has {} pending tasks", n)
            }
        }
    }
}
