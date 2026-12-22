use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::time::Duration;

pub type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

#[derive(Deserialize, PartialEq)]
#[serde(rename_all = "lowercase")]
pub enum Api {
    Ollama,
    OpenAi,
}

#[derive(Deserialize, Clone, Copy, PartialEq)]
#[serde(rename_all = "lowercase")]
pub enum Cloud {
    Gemini,
    Openrouter,
    Cloudflare,
}

pub const CF_MODELS: [&str; 3] = [
    "@cf/google/gemma-4-26b-a4b-it",
    "@cf/zai-org/glm-4.7-flash",
    "@cf/nvidia/nemotron-3-120b-a12b",
];

#[derive(Deserialize)]
pub struct Provider {
    pub api: Api,
    #[serde(default)]
    pub cloud: Option<Cloud>,
    #[serde(default)]
    pub token: String,
    #[serde(default)]
    pub account_id: String,
    port: u16,
}

#[derive(Deserialize)]
pub struct Lookup {
    pub provider: Provider,
    #[serde(default)]
    pub model: String,
}

#[derive(Serialize)]
pub struct Model {
    id: String,
    pub options: Vec<Value>,
    pub vision: Option<bool>,
    pub unavailable: String,
}

fn agent(seconds: u64) -> ureq::Agent {
    ureq::Agent::config_builder()
        .timeout_global(Some(Duration::from_secs(seconds)))
        .proxy(None)
        .max_redirects(0)
        .build()
        .into()
}

fn cloud_model_id(cloud: Cloud, id: &str) -> Option<String> {
    let id = id.trim();
    match cloud {
        Cloud::Cloudflare => CF_MODELS.contains(&id).then(|| id.to_owned()),
        Cloud::Openrouter => {
            (id.ends_with(":free") || id == "openrouter/free").then(|| id.to_string())
        }
        Cloud::Gemini => {
            let stripped = id.strip_prefix("models/").unwrap_or(id);
            let lower = stripped.to_ascii_lowercase();
            (lower.starts_with("gemini-")
                && !["image", "audio", "embedding", "live", "tts", "robotics"]
                    .iter()
                    .any(|blocked| lower.contains(blocked)))
            .then(|| stripped.to_string())
        }
    }
}

fn cloud_efforts(cloud: Cloud, id: &str) -> Vec<Value> {
    if cloud != Cloud::Gemini {
        return vec![];
    }
    let levels: &[&str] = match id {
        "gemini-4-hydrogen" | "gemini-4-neon" => &["low", "medium", "high", "xhigh"],
        "gemini-3.6-flash"
        | "gemini-3.5-flash-lite"
        | "gemini-3.1-flash-lite"
        | "gemini-3-flash-preview" => &["low", "medium", "high"],
        "gemini-2.5-flash" | "gemini-2.5-flash-lite" => &["none", "low", "medium", "high"],
        "gemini-2.5-pro" => &["low", "medium", "high"],
        _ => return vec![],
    };
    levels.iter().map(|level| json!(level)).collect()
}

fn cloud_result<T>(result: std::result::Result<T, ureq::Error>, cloud: bool) -> Result<T> {
    match result {
        Ok(value) => Ok(value),
        Err(ureq::Error::StatusCode(status)) if cloud => {
            Err(format!("Cloud provider returned HTTP {status}").into())
        }
        Err(_) if cloud => Err("Cloud provider request failed".into()),
        Err(error) => Err(error.into()),
    }
}

impl Provider {
    pub fn is_cloud(&self) -> bool {
        self.cloud.is_some()
    }

    fn cloud_base(&self) -> Result<Option<String>> {
        let Some(cloud) = self.cloud else {
            return Ok(None);
        };
        if self.api != Api::OpenAi || self.port != 0 {
            return Err("Cloud providers must use the OpenAI-compatible API on port 0".into());
        }
        if self.token.trim().is_empty() {
            return Err("Connect a session key for this cloud provider".into());
        }
        Ok(Some(match cloud {
            Cloud::Gemini => "https://generativelanguage.googleapis.com/v1beta/openai".into(),
            Cloud::Openrouter => "https://openrouter.ai/api/v1".into(),
            Cloud::Cloudflare => {
                let id = &self.account_id;
                if id.len() != 32 || !id.bytes().all(|b| b.is_ascii_hexdigit()) {
                    return Err("Enter a 32-digit hexadecimal Cloudflare Account ID".into());
                }
                format!("https://api.cloudflare.com/client/v4/accounts/{id}/ai")
            }
        }))
    }

    fn url(&self, path: &str) -> Result<String> {
        if let Some(base) = self.cloud_base()? {
            if self.cloud == Some(Cloud::Cloudflare) {
                return Ok(format!("{base}{path}"));
            }
            let suffix = path
                .strip_prefix("/v1")
                .ok_or("Invalid cloud provider path")?;
            return Ok(format!("{base}{suffix}"));
        }
        Ok(format!("http://127.0.0.1:{}{path}", self.port))
    }

    pub fn models(&self) -> Result<Vec<Model>> {
        let (path, list, key) = if self.cloud == Some(Cloud::Cloudflare) {
            (
                "/models/search?task=Text%20Generation&per_page=100",
                "result",
                "name",
            )
        } else {
            match self.api {
                Api::Ollama => ("/api/tags", "models", "name"),
                Api::OpenAi => ("/v1/models", "data", "id"),
            }
        };
        let cloud = self.is_cloud();
        let mut request = agent(5).get(self.url(path)?);
        if cloud {
            request = request.header("Authorization", format!("Bearer {}", self.token.trim()));
        }
        let data: Value = cloud_result(request.call(), cloud)?
            .body_mut()
            .read_json()?;
        self.parse_models(&data, list, key)
    }

    fn parse_models(&self, data: &Value, list: &str, key: &str) -> Result<Vec<Model>> {
        let entries = data[list]
            .as_array()
            .ok_or("Unexpected model catalog format")?;
        let mut models: Vec<Model> = entries
            .iter()
            .filter_map(|entry| {
                let raw = entry[key].as_str()?.trim();
                if raw.is_empty() {
                    return None;
                }
                let name = match self.cloud {
                    Some(cloud) => cloud_model_id(cloud, raw)?,
                    None => raw.to_string(),
                };
                Some(self.describe(&name, entry))
            })
            .collect();
        if self.cloud == Some(Cloud::Cloudflare) {
            models.sort_by_key(|model| {
                CF_MODELS
                    .iter()
                    .position(|id| id == &model.id)
                    .unwrap_or(usize::MAX)
            });
            if models.is_empty() {
                return Err("No supported Cloudflare models in catalog".into());
            }
        }
        Ok(models)
    }

    pub fn details(&self, id: &str) -> Result<Model> {
        if let Some(cloud) = self.cloud {
            self.cloud_base()?;
            let id = cloud_model_id(cloud, id).ok_or("Selected cloud model is not allowed")?;
            let options = cloud_efforts(cloud, &id);
            let vision = (cloud == Cloud::Cloudflare).then(|| id == CF_MODELS[0]);
            return Ok(Model {
                id,
                options,
                vision,
                unavailable: "".into(),
            });
        }
        let model = match self.api {
            Api::Ollama => {
                let data: Value = agent(8)
                    .post(self.url("/api/show")?)
                    .send_json(json!({"model":id}))?
                    .body_mut()
                    .read_json()?;
                self.describe(id, &data)
            }
            Api::OpenAi => self
                .models()?
                .into_iter()
                .find(|m| m.id == id)
                .ok_or("Selected model is no longer listed")?,
        };
        if !model.unavailable.is_empty() {
            return Err(model.unavailable.into());
        }
        Ok(model)
    }

    fn describe(&self, id: &str, data: &Value) -> Model {
        let caps = data["capabilities"].as_array();
        let remote = self.cloud.is_none()
            && (data["remote_host"].as_str().is_some_and(|s| !s.is_empty())
                || data["remote_model"].as_str().is_some_and(|s| !s.is_empty())
                || (self.api == Api::Ollama && (id.ends_with(":cloud") || id.ends_with("-cloud"))));
        let unavailable = if remote {
            "Remote model - local only"
        } else if self.api == Api::Ollama && caps.is_some_and(|c| !c.contains(&json!("completion")))
        {
            "Not a chat model"
        } else {
            ""
        };
        // A generic "reasoning" flag doesn't tell us which values a server accepts.
        let values = match self.api {
            Api::Ollama => data["thinking"]["values"].as_array(),
            Api::OpenAi => data["supported_reasoning_efforts"]
                .as_array()
                .or_else(|| data["reasoning_efforts"].as_array()),
        };
        let options = if let Some(cloud) = self.cloud {
            cloud_efforts(cloud, id)
        } else {
            values
                .into_iter()
                .flatten()
                .filter(|v| {
                    (self.api == Api::Ollama && v.is_boolean())
                        || v.as_str().is_some_and(|s| !s.is_empty() && s.len() <= 32)
                })
                .cloned()
                .collect()
        };
        let vision = if self.cloud == Some(Cloud::Cloudflare) {
            Some(id == CF_MODELS[0])
        } else {
            caps.map(|c| c.contains(&json!("vision")))
        };
        Model {
            id: id.into(),
            options,
            vision,
            unavailable: unavailable.into(),
        }
    }

    pub fn send(&self, body: &Value) -> Result<ureq::http::Response<ureq::Body>> {
        let path = match self.api {
            Api::Ollama => "/api/chat",
            Api::OpenAi => "/v1/chat/completions",
        };
        let cloud = self.is_cloud();
        let mut request = agent(240).post(self.url(path)?);
        if cloud {
            request = request.header("Authorization", format!("Bearer {}", self.token.trim()));
        }
        cloud_result(request.send_json(body), cloud)
    }
}

impl Model {
    pub fn id(&self) -> &str {
        &self.id
    }

    pub fn validate(&self, choice: &Value, images: bool) -> Result<()> {
        if !choice.is_null() && !self.options.contains(choice) {
            return Err("Unsupported thinking option. Refresh the model settings.".into());
        }
        if images && self.vision == Some(false) {
            return Err("The selected model does not accept images.".into());
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn provider(value: Value) -> Provider {
        serde_json::from_value(value).unwrap()
    }

    #[test]
    fn cloud_urls_are_fixed_and_strip_v1() {
        let gemini = provider(json!({"api":"openai","cloud":"gemini","port":0,"token":"secret"}));
        assert_eq!(
            gemini.url("/v1/models").unwrap(),
            "https://generativelanguage.googleapis.com/v1beta/openai/models"
        );
        let openrouter =
            provider(json!({"api":"openai","cloud":"openrouter","port":0,"token":"secret"}));
        assert_eq!(
            openrouter.url("/v1/chat/completions").unwrap(),
            "https://openrouter.ai/api/v1/chat/completions"
        );
    }

    #[test]
    fn cloud_rejects_missing_key_and_wrong_shape() {
        let missing = provider(json!({"api":"openai","cloud":"gemini","port":0}));
        assert!(missing
            .url("/v1/models")
            .unwrap_err()
            .to_string()
            .contains("session key"));
        let wrong_port =
            provider(json!({"api":"openai","cloud":"gemini","port":1,"token":"secret"}));
        assert!(wrong_port.url("/v1/models").is_err());
        let wrong_api =
            provider(json!({"api":"ollama","cloud":"gemini","port":0,"token":"secret"}));
        assert!(wrong_api.url("/v1/models").is_err());
    }

    #[test]
    fn gemini_efforts_match_details_and_catalog() {
        let gemini = provider(json!({"api":"openai","cloud":"gemini","port":0,"token":"secret"}));
        let details = gemini.details("gemini-4-hydrogen").unwrap();
        let catalog = gemini.describe(
            "gemini-4-hydrogen",
            &json!({"id":"models/gemini-4-hydrogen"}),
        );
        assert_eq!(details.options, catalog.options);
        assert_eq!(
            details.options,
            vec![json!("low"), json!("medium"), json!("high"), json!("xhigh")]
        );
        details.validate(&json!("xhigh"), false).unwrap();
        assert!(details.validate(&json!("none"), false).is_err());
        assert_eq!(
            cloud_efforts(Cloud::Gemini, "gemini-2.5-flash"),
            vec![json!("none"), json!("low"), json!("medium"), json!("high")]
        );
        assert!(cloud_efforts(Cloud::Openrouter, "vendor/model:free").is_empty());
        assert!(cloud_efforts(Cloud::Gemini, "gemini-unknown").is_empty());
    }

    #[test]
    fn cloud_catalog_filters_free_and_chat_models() {
        assert_eq!(
            cloud_model_id(Cloud::Openrouter, "vendor/model:free").unwrap(),
            "vendor/model:free"
        );
        assert_eq!(
            cloud_model_id(Cloud::Openrouter, "openrouter/free").unwrap(),
            "openrouter/free"
        );
        assert!(cloud_model_id(Cloud::Openrouter, "vendor/model").is_none());
        assert_eq!(
            cloud_model_id(Cloud::Gemini, "models/gemini-2.5-flash").unwrap(),
            "gemini-2.5-flash"
        );
        for blocked in [
            "gemini-image",
            "gemini-audio",
            "gemini-embedding",
            "gemini-live",
            "gemini-tts",
            "gemini-robotics",
        ] {
            assert!(
                cloud_model_id(Cloud::Gemini, blocked).is_none(),
                "{blocked}"
            );
        }
        assert!(cloud_model_id(Cloud::Gemini, "models/not-gemini-chat").is_none());
    }

    fn cloudflare() -> Provider {
        provider(json!({
            "api":"openai","cloud":"cloudflare","port":0,"token":"secret",
            "account_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        }))
    }

    #[test]
    fn cloudflare_urls_keep_v1_and_validate_account() {
        let cf = cloudflare();
        assert_eq!(
            cf.url("/v1/chat/completions").unwrap(),
            "https://api.cloudflare.com/client/v4/accounts/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/ai/v1/chat/completions"
        );
        assert_eq!(
            cf.url("/models/search?task=Text%20Generation&per_page=100").unwrap(),
            "https://api.cloudflare.com/client/v4/accounts/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/ai/models/search?task=Text%20Generation&per_page=100"
        );
        for bad in [
            "",
            "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "gggggggggggggggggggggggggggggggg",
        ] {
            let malformed = provider(json!({
                "api":"openai","cloud":"cloudflare","port":0,"token":"secret","account_id":bad
            }));
            assert!(
                malformed
                    .url("/v1/models")
                    .unwrap_err()
                    .to_string()
                    .contains("32-digit hexadecimal"),
                "{bad}"
            );
        }
    }

    #[test]
    fn cloudflare_catalog_is_curated_sorted_and_visual() {
        let cf = cloudflare();
        let sample = json!({"result":[
            {"name":"@cf/nvidia/nemotron-3-120b-a12b"},
            {"name":"@cf/meta/llama-4-scout-17b-paid-only"},
            {"name":"@cf/google/gemma-4-26b-a4b-it"},
            {"name":"@cf/zai-org/glm-4.7-flash"}
        ]});
        let models = cf.parse_models(&sample, "result", "name").unwrap();
        let ids: Vec<&str> = models.iter().map(|m| m.id()).collect();
        assert_eq!(ids, CF_MODELS);
        assert_eq!(models[0].vision, Some(true));
        assert_eq!(models[1].vision, Some(false));
        assert_eq!(models[2].vision, Some(false));
        assert!(models.iter().all(|m| m.options.is_empty()));
        let empty = json!({"result":[{"name":"@cf/meta/paid-only"}]});
        assert!(cf.parse_models(&empty, "result", "name").is_err());

        let details = cf.details("@cf/google/gemma-4-26b-a4b-it").unwrap();
        assert_eq!(details.vision, Some(true));
        assert!(details.options.is_empty());
        details.validate(&json!(null), false).unwrap();
        details.validate(&json!(null), true).unwrap();
        let other = cf.details("@cf/zai-org/glm-4.7-flash").unwrap();
        assert_eq!(other.vision, Some(false));
        assert!(other.validate(&json!(null), true).is_err());
        assert!(cf.details("@cf/meta/paid-only").is_err());
        assert!(cf.details("gemma-4").is_err());
    }
}
