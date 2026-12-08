use anyhow::{anyhow, Context, Result};
use futures_util::StreamExt;
use reqwest::header::{AUTHORIZATION, LOCATION, RANGE};
use reqwest::redirect::Policy;
use reqwest::{Client, StatusCode};
use serde_json::Value;
use std::path::{Path, PathBuf};
use std::time::Duration;
use tokio::fs::{self, File, OpenOptions};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tracing::{info, warn};
use url::Url;

const MAX_REDIRECTS: usize = 10;
const MAX_ATTEMPTS: usize = 4;

/// Basic Auth credentials must ONLY be sent to Earthdata URS hosts, never to
/// S3 / CloudFront presigned redirect targets.
pub fn should_send_earthdata_auth(url: &Url) -> bool {
    match url.host_str() {
        Some(host) => {
            let h = host.to_ascii_lowercase();
            h == "earthdata.nasa.gov" || h.ends_with(".earthdata.nasa.gov")
        }
        None => false,
    }
}

pub async fn is_valid_zip_file(path: &Path) -> bool {
    let mut file = match File::open(path).await {
        Ok(f) => f,
        Err(_) => return false,
    };
    let meta = match file.metadata().await {
        Ok(m) => m,
        Err(_) => return false,
    };
    if meta.len() < 100 {
        return false;
    }
    let mut magic = [0u8; 4];
    if file.read_exact(&mut magic).await.is_err() {
        return false;
    }
    &magic == b"PK\x03\x04" || &magic == b"PK\x05\x06"
}

fn parse_asf_search_response(val: &Value) -> Option<(String, Option<u64>)> {
    let item = val
        .as_array()
        .and_then(|outer| outer.first())
        .and_then(|inner| inner.as_array())
        .and_then(|arr| arr.first())
        .or_else(|| val.as_array().and_then(|arr| arr.first()))?;

    let url = item
        .get("url")
        .or_else(|| item.get("downloadUrl"))
        .and_then(|v| v.as_str())?
        .to_string();

    let expected_bytes = item
        .get("bytes")
        .and_then(|v| v.as_u64())
        .or_else(|| {
            item.get("bytes")
                .and_then(|v| v.as_str())
                .and_then(|s| s.parse::<u64>().ok())
        })
        .or_else(|| {
            item.get("sizeMB")
                .and_then(|v| v.as_f64())
                .map(|mb| (mb * 1024.0 * 1024.0) as u64)
        });

    Some((url, expected_bytes))
}

async fn resolve_granule_info(client: &Client, granule: &str) -> Result<(String, Option<u64>)> {
    let query_url = format!(
        "https://api.daac.asf.alaska.edu/services/search/param?granule_list={}&output=json",
        granule
    );
    let resp = client
        .get(&query_url)
        .send()
        .await
        .with_context(|| format!("ASF metadata request failed for {}", granule))?;
    if !resp.status().is_success() {
        return Err(anyhow!(
            "ASF search API returned HTTP {} for {}",
            resp.status(),
            granule
        ));
    }
    let val: Value = resp
        .json()
        .await
        .context("Failed parsing ASF search JSON response")?;
    parse_asf_search_response(&val)
        .ok_or_else(|| anyhow!("Granule {} not found in ASF search results", granule))
}

async fn download_once(
    client: &Client,
    initial_url: &Url,
    part_path: &Path,
    expected_bytes: Option<u64>,
    username: &str,
    password: &str,
) -> Result<()> {
    let mut resume_from = match fs::metadata(part_path).await {
        Ok(m) => m.len(),
        Err(_) => 0,
    };

    let mut current_url = initial_url.clone();
    let mut final_resp = None;

    for _ in 0..MAX_REDIRECTS {
        let is_urs = should_send_earthdata_auth(&current_url);
        let mut req = client.get(current_url.clone());

        if is_urs {
            req = req.basic_auth(username, Some(password));
        } else if resume_from > 0 {
            req = req.header(RANGE, format!("bytes={}-", resume_from));
        }

        let resp = req
            .send()
            .await
            .with_context(|| format!("HTTP GET failed for {}", current_url))?;

        let status = resp.status();
        if status.is_redirection() {
            let loc = resp
                .headers()
                .get(LOCATION)
                .and_then(|v| v.to_str().ok())
                .ok_or_else(|| anyhow!("Redirect {} without Location header", status))?;
            current_url = current_url
                .join(loc)
                .with_context(|| format!("Invalid redirect Location: {}", loc))?;
            continue;
        }

        if status == StatusCode::UNAUTHORIZED {
            return Err(anyhow!(
                "Earthdata authentication failed (401 Unauthorized) at {}",
                current_url.host_str().unwrap_or("unknown")
            ));
        }

        if status == StatusCode::RANGE_NOT_SATISFIABLE {
            // Existing .part may already be complete or mismatched; reset and retry
            let _ = fs::remove_file(part_path).await;
            return Err(anyhow!("HTTP 416 Range Not Satisfiable; cleared partial file"));
        }

        if !status.is_success() {
            return Err(anyhow!(
                "Download returned HTTP {} from {}",
                status,
                current_url.host_str().unwrap_or("unknown")
            ));
        }

        final_resp = Some(resp);
        break;
    }

    let resp = final_resp.ok_or_else(|| anyhow!("Exceeded {} redirects", MAX_REDIRECTS))?;
    let is_partial = resp.status() == StatusCode::PARTIAL_CONTENT;

    if !is_partial {
        resume_from = 0;
    }

    let mut file = if is_partial && resume_from > 0 {
        OpenOptions::new()
            .create(true)
            .append(true)
            .open(part_path)
            .await?
    } else {
        OpenOptions::new()
            .create(true)
            .write(true)
            .truncate(true)
            .open(part_path)
            .await?
    };

    let mut stream = resp.bytes_stream();
    let mut downloaded = resume_from;
    while let Some(chunk) = stream.next().await {
        let bytes = chunk.context("Stream read error during SLC download")?;
        file.write_all(&bytes).await?;
        downloaded += bytes.len() as u64;
    }
    file.flush().await?;
    drop(file);

    if let Some(exp) = expected_bytes {
        // ASF search API sometimes reports exact bytes or approximate sizeMB;
        // enforce strict exact match only when raw `bytes` is realistic (>1MB)
        if exp > 1_000_000 && downloaded + 1024 * 1024 < exp {
            return Err(anyhow!(
                "Incomplete download: got {} bytes, expected ~{} bytes",
                downloaded,
                exp
            ));
        }
    }

    if !is_valid_zip_file(part_path).await {
        let _ = fs::remove_file(part_path).await;
        return Err(anyhow!(
            "Downloaded file {} is not a valid ZIP archive (likely HTML error page)",
            part_path.display()
        ));
    }

    Ok(())
}

pub async fn ensure_slc_downloaded(
    granule: &str,
    slc_cache_dir: &Path,
    username: &str,
    password: &str,
) -> Result<PathBuf> {
    if username.is_empty() || password.is_empty() {
        return Err(anyhow!(
            "ASF/Earthdata credentials missing (set ASF_USERNAME/ASF_PASSWORD or HYP3_USERNAME/HYP3_PASSWORD)"
        ));
    }

    fs::create_dir_all(slc_cache_dir).await?;
    let final_path = slc_cache_dir.join(format!("{}.zip", granule));
    if is_valid_zip_file(&final_path).await {
        info!("Reusing cached SLC: {}", final_path.display());
        return Ok(final_path);
    }

    let part_path = slc_cache_dir.join(format!("{}.zip.part", granule));
    let client = Client::builder()
        .redirect(Policy::none())
        .cookie_store(true)
        .connect_timeout(Duration::from_secs(30))
        .timeout(Duration::from_secs(3600))
        .user_agent("GeoDesk-InSAR-Worker/0.1")
        .build()?;

    let (download_url_str, expected_bytes) = resolve_granule_info(&client, granule).await?;
    let download_url = Url::parse(&download_url_str)
        .with_context(|| format!("Invalid ASF download URL: {}", download_url_str))?;

    info!(
        "Downloading SLC {} from {} (expected ~{:?} bytes)",
        granule, download_url, expected_bytes
    );

    let mut last_err = None;
    for attempt in 1..=MAX_ATTEMPTS {
        match download_once(
            &client,
            &download_url,
            &part_path,
            expected_bytes,
            username,
            password,
        )
        .await
        {
            Ok(()) => {
                fs::rename(&part_path, &final_path).await?;
                info!("Finished SLC download: {}", final_path.display());
                return Ok(final_path);
            }
            Err(e) => {
                warn!(
                    "SLC download attempt {}/{} failed for {}: {}",
                    attempt, MAX_ATTEMPTS, granule, e
                );
                last_err = Some(e);
                if attempt < MAX_ATTEMPTS {
                    let backoff_secs = 5u64 * 3u64.pow((attempt - 1) as u32);
                    tokio::time::sleep(Duration::from_secs(backoff_secs)).await;
                }
            }
        }
    }

    Err(last_err.unwrap_or_else(|| anyhow!("Failed downloading {}", granule)))
}

pub async fn download_pair(
    granule1: &str,
    granule2: &str,
    slc_cache_dir: &Path,
    username: &str,
    password: &str,
) -> Result<(PathBuf, PathBuf)> {
    tokio::try_join!(
        ensure_slc_downloaded(granule1, slc_cache_dir, username, password),
        ensure_slc_downloaded(granule2, slc_cache_dir, username, password),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_should_send_earthdata_auth() {
        let urs = Url::parse("https://urs.earthdata.nasa.gov/oauth/authorize?client_id=foo").unwrap();
        let root_ed = Url::parse("https://earthdata.nasa.gov/login").unwrap();
        let asf = Url::parse("https://datapool.asf.alaska.edu/SLC/SA/S1A.zip").unwrap();
        let s3 = Url::parse("https://d12345.cloudfront.net/S1A.zip?Signature=abc").unwrap();
        let aws = Url::parse("https://asf-ngap2w-p-s1-slc-7b42.s3.us-west-2.amazonaws.com/foo").unwrap();
        let spoof = Url::parse("https://evil-earthdata.nasa.gov.attacker.com/").unwrap();

        assert!(should_send_earthdata_auth(&urs));
        assert!(should_send_earthdata_auth(&root_ed));
        assert!(!should_send_earthdata_auth(&asf));
        assert!(!should_send_earthdata_auth(&s3));
        assert!(!should_send_earthdata_auth(&aws));
        assert!(!should_send_earthdata_auth(&spoof));
        // Ensure reqwest AUTHORIZATION header constant is referenced cleanly
        assert_eq!(AUTHORIZATION.as_str(), "authorization");
    }

    #[test]
    fn test_parse_asf_search_response() {
        let json: Value = serde_json::json!([[{
            "granuleName": "S1A_IW_SLC__1SDV_20260108T114631",
            "url": "https://datapool.asf.alaska.edu/SLC/SA/S1A.zip",
            "bytes": 4200000000u64
        }]]);
        let (url, bytes) = parse_asf_search_response(&json).unwrap();
        assert_eq!(url, "https://datapool.asf.alaska.edu/SLC/SA/S1A.zip");
        assert_eq!(bytes, Some(4200000000));
    }
}
