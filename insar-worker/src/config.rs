use std::env;
use std::path::PathBuf;

#[derive(Debug, Clone)]
pub struct Config {
    pub redis_url: String,
    pub asf_username: String,
    pub asf_password: String,
    pub shared_base_dir: PathBuf,
    pub cache_dir: PathBuf,
    pub work_dir: PathBuf,
    pub isce_python: String,
    pub scripts_dir: PathBuf,
    pub isce_threads: usize,
    pub min_free_disk_gb: f64,
    pub max_slc_cache_gb: f64,
    pub poll_interval_secs: u64,
    pub job_timeout_secs: u64,
    pub http_port: u16,
}

impl Config {
    pub fn from_env() -> Self {
        Self::from_lookup(|k| env::var(k).ok())
    }

    pub fn from_lookup<F>(lookup: F) -> Self
    where
        F: Fn(&str) -> Option<String>,
    {
        let get_non_empty = |key: &str| -> Option<String> {
            lookup(key).map(|v| v.trim().to_string()).filter(|v| !v.is_empty())
        };

        let asf_username = get_non_empty("ASF_USERNAME")
            .or_else(|| get_non_empty("HYP3_USERNAME"))
            .unwrap_or_default();
        let asf_password = get_non_empty("ASF_PASSWORD")
            .or_else(|| get_non_empty("HYP3_PASSWORD"))
            .unwrap_or_default();

        Self {
            redis_url: get_non_empty("REDIS_URL")
                .unwrap_or_else(|| "redis://redis:6379/0".to_string()),
            asf_username,
            asf_password,
            shared_base_dir: PathBuf::from(
                get_non_empty("SHARED_BASE_DIR")
                    .unwrap_or_else(|| "/app/alaska_descargas/shared".to_string()),
            ),
            cache_dir: PathBuf::from(
                get_non_empty("CACHE_DIR")
                    .unwrap_or_else(|| "/app/alaska_descargas/.local_insar_cache".to_string()),
            ),
            work_dir: PathBuf::from(
                get_non_empty("WORK_DIR").unwrap_or_else(|| "/tmp/insar_work".to_string()),
            ),
            isce_python: get_non_empty("ISCE_PYTHON").unwrap_or_else(|| "python3".to_string()),
            scripts_dir: PathBuf::from(
                get_non_empty("SCRIPTS_DIR").unwrap_or_else(|| "/app/scripts".to_string()),
            ),
            isce_threads: get_non_empty("ISCE_THREADS")
                .and_then(|v| v.parse::<usize>().ok())
                .filter(|&v| v > 0)
                .unwrap_or(4),
            min_free_disk_gb: get_non_empty("MIN_FREE_DISK_GB")
                .and_then(|v| v.parse::<f64>().ok())
                .filter(|&v| v > 0.0)
                .unwrap_or(35.0),
            max_slc_cache_gb: get_non_empty("MAX_SLC_CACHE_GB")
                .and_then(|v| v.parse::<f64>().ok())
                .filter(|&v| v > 0.0)
                .unwrap_or(30.0),
            poll_interval_secs: get_non_empty("POLL_INTERVAL_SECS")
                .and_then(|v| v.parse::<u64>().ok())
                .filter(|&v| v > 0)
                .unwrap_or(15),
            job_timeout_secs: get_non_empty("JOB_TIMEOUT_SECS")
                .and_then(|v| v.parse::<u64>().ok())
                .filter(|&v| v > 0)
                .unwrap_or(14_400),
            http_port: get_non_empty("HTTP_PORT")
                .and_then(|v| v.parse::<u16>().ok())
                .unwrap_or(8090),
        }
    }

    pub fn slc_cache_dir(&self) -> PathBuf {
        self.cache_dir.join("slc")
    }

    pub fn orbit_cache_dir(&self) -> PathBuf {
        self.cache_dir.join("orbits")
    }

    pub fn dem_cache_dir(&self) -> PathBuf {
        self.cache_dir.join("dem")
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashMap;

    #[test]
    fn test_config_defaults_and_hyp3_fallback() {
        let mut map = HashMap::new();
        map.insert("HYP3_USERNAME", "geo_user");
        map.insert("HYP3_PASSWORD", "geo_pass");
        map.insert("ISCE_THREADS", "2");
        map.insert("HTTP_PORT", "9090");

        let cfg = Config::from_lookup(|k| map.get(k).map(|s| s.to_string()));
        assert_eq!(cfg.asf_username, "geo_user");
        assert_eq!(cfg.asf_password, "geo_pass");
        assert_eq!(cfg.isce_threads, 2);
        assert_eq!(cfg.http_port, 9090);
        assert_eq!(cfg.redis_url, "redis://redis:6379/0");
        assert_eq!(cfg.min_free_disk_gb, 35.0);
        assert_eq!(cfg.max_slc_cache_gb, 30.0);
        assert_eq!(cfg.job_timeout_secs, 14_400);
    }

    #[test]
    fn test_asf_overrides_hyp3() {
        let mut map = HashMap::new();
        map.insert("HYP3_USERNAME", "hyp3_u");
        map.insert("ASF_USERNAME", "asf_u");

        let cfg = Config::from_lookup(|k| map.get(k).map(|s| s.to_string()));
        assert_eq!(cfg.asf_username, "asf_u");
    }
}
