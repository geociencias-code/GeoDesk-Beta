use crate::config::Config;
use crate::models::{JobRequest, ManualJobInput};
use crate::redis_coord::RedisCoord;
use crate::shared_storage::{free_disk_gb, pair_key_from_granules};
use axum::extract::{Path, State};
use axum::http::StatusCode;
use axum::response::IntoResponse;
use axum::routing::{get, post};
use axum::{Json, Router};
use chrono::Utc;
use serde_json::json;
use std::sync::Arc;

#[derive(Clone)]
pub struct AppState {
    pub config: Arc<Config>,
    pub redis: RedisCoord,
}

pub fn build_router(state: AppState) -> Router {
    Router::new()
        .route("/health", get(health_handler))
        .route("/jobs/:id", get(get_job_handler))
        .route("/jobs", post(create_job_handler))
        .route("/pause", post(pause_handler))
        .route("/resume", post(resume_handler))
        .with_state(state)
}

async fn health_handler(State(state): State<AppState>) -> impl IntoResponse {
    let overview = state.redis.get_overview().await.ok();
    let free_gb = free_disk_gb(&state.config.shared_base_dir).unwrap_or(-1.0);
    (
        StatusCode::OK,
        Json(json!({
            "ok": true,
            "service": "insar-worker",
            "isce_threads": state.config.isce_threads,
            "free_disk_gb": (free_gb * 100.0).round() / 100.0,
            "overview": overview,
        })),
    )
}

async fn get_job_handler(
    State(state): State<AppState>,
    Path(job_id): Path<String>,
) -> impl IntoResponse {
    match state.redis.get_job_status(&job_id).await {
        Ok(Some(status)) => (StatusCode::OK, Json(json!({ "ok": true, "job": status }))),
        Ok(None) => (
            StatusCode::NOT_FOUND,
            Json(json!({ "ok": false, "error": format!("Job '{}' not found", job_id) })),
        ),
        Err(e) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({ "ok": false, "error": e.to_string() })),
        ),
    }
}

async fn create_job_handler(
    State(state): State<AppState>,
    Json(input): Json<ManualJobInput>,
) -> impl IntoResponse {
    let pair_key = match pair_key_from_granules(&input.granule1, &input.granule2) {
        Some(pk) => pk,
        None => {
            return (
                StatusCode::BAD_REQUEST,
                Json(json!({ "ok": false, "error": "Could not parse acquisition dates from granule names" })),
            )
        }
    };

    let job_id = format!(
        "local_{}_{}_{}_{}",
        input.track, input.frame, input.year, pair_key
    );
    let output_dir = input.output_dir.unwrap_or_else(|| {
        state
            .config
            .shared_base_dir
            .join(format!("track{}_frame{}", input.track, input.frame))
            .join(input.year.to_string())
            .to_string_lossy()
            .to_string()
    });
    let bbox = input.bbox.unwrap_or([13.28, -89.83, 14.05, -88.06]);

    let req = JobRequest {
        job_id: job_id.clone(),
        track: input.track,
        frame: input.frame,
        year: input.year,
        granule1: input.granule1,
        granule2: input.granule2,
        pair_key,
        looks: input.looks.unwrap_or_else(|| "20x4".to_string()),
        bbox,
        output_dir,
        enqueued_at: Some(Utc::now().to_rfc3339()),
    };

    match state.redis.enqueue_manual_job(&req).await {
        Ok(enqueued) => (
            StatusCode::ACCEPTED,
            Json(json!({
                "ok": true,
                "job_id": job_id,
                "newly_enqueued": enqueued,
                "output_dir": req.output_dir,
            })),
        ),
        Err(e) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({ "ok": false, "error": e.to_string() })),
        ),
    }
}

async fn pause_handler(State(state): State<AppState>) -> impl IntoResponse {
    match state.redis.set_paused(true).await {
        Ok(()) => (StatusCode::OK, Json(json!({ "ok": true, "paused": true }))),
        Err(e) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({ "ok": false, "error": e.to_string() })),
        ),
    }
}

async fn resume_handler(State(state): State<AppState>) -> impl IntoResponse {
    match state.redis.set_paused(false).await {
        Ok(()) => (StatusCode::OK, Json(json!({ "ok": true, "paused": false }))),
        Err(e) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({ "ok": false, "error": e.to_string() })),
        ),
    }
}
