use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::time::Duration;

pub type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

#[derive(Deserialize, PartialEq)]
#[serde(rename_all = "lowercase")]
pub enum Api {
    Ollama,
    OpenAi,
    Anthropic,
}

#[derive(Deserialize, Clone, Copy, PartialEq)]
#[serde(rename_all = "lowercase")]
pub enum Cloud {
    Gemini,
    Openrouter,
    Cloudflare,
    Openai,
    Anthropic,
}

#[derive(Deserialize)]
pub struct Provider {
    pub api: Api,
    #[serde(default)]
    pub cloud: Option<Cloud>,
    #[serde(default)]
    pub token: String,
    #[serde(default)]
    pub account_id: String,
    #[serde(default)]
    host: String,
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
    pub tools: Option<bool>,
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

fn stream_agent() -> ureq::Agent {
    ureq::Agent::config_builder()
        .http_status_as_error(false)
        .proxy(None)
        .max_redirects(0)
        .timeout_connect(Some(Duration::from_secs(10)))
        .timeout_send_request(Some(Duration::from_secs(30)))
        .timeout_send_body(Some(Duration::from_secs(30)))
        // Streaming generation can legitimately take minutes on a CPU-local
        // model. Bound transport stalls, not total answer length: every chunk
        // restarts this read timeout. There is deliberately no separate header
        // deadline; some local servers send no bytes until prefill finishes.
        .timeout_per_read(Some(Duration::from_secs(300)))
        .build()
        .into()
}

// Catalogs list every model they host; only obvious non-chat ids are hidden.
// OpenRouter stays on free models so a session key cannot run up a bill.
fn cloud_model_id(cloud: Cloud, id: &str) -> Option<String> {
    let id = id.trim().strip_prefix("models/").unwrap_or(id.trim());
    let lower = id.to_ascii_lowercase();
    let non_chat = [
        "embed",
        "tts",
        "whisper",
        "image",
        "audio",
        "moderation",
        "dall-e",
        "transcribe",
        "realtime",
    ]
    .iter()
    .any(|word| lower.contains(word));
    let completion_only = cloud == Cloud::Openai
        && (lower.ends_with("-instruct")
            || lower.starts_with("davinci")
            || lower.starts_with("babbage"));
    let paid = cloud == Cloud::Openrouter && !(id.ends_with(":free") || id == "openrouter/free");
    (!id.is_empty() && !non_chat && !completion_only && !paid).then(|| id.to_string())
}

// Cloudflare's catalog entries carry [{property_id, value}] capability flags.
fn cf_property(data: &Value, id: &str) -> bool {
    data["properties"].as_array().is_some_and(|props| {
        props
            .iter()
            .any(|p| p["property_id"] == id && p["value"] == "true")
    })
}

fn rejected_tool_parameter(error: &Value) -> Option<&str> {
    // OpenAI reports error.param. FastAPI lists invalid fields under detail[].loc.
    // Keep only known request fields, never the submitted values or the full body.
    let fields = error["detail"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(|item| item["loc"].as_array())
        .filter_map(|path| {
            let index = usize::from(path.first()?.as_str()? == "body");
            path.get(index)?.as_str()
        });
    error["error"]["param"]
        .as_str()
        .into_iter()
        .chain(fields)
        .find(|field| {
            matches!(
                *field,
                "tools" | "tool_choice" | "parallel_tool_calls" | "functions" | "function_call"
            )
        })
}

fn provider_error_detail(body: &str) -> String {
    let Ok(value) = serde_json::from_str::<Value>(body) else {
        return String::new();
    };
    let openrouter_raw = value["error"]["metadata"]["raw"]
        .as_str()
        .or_else(|| value["error"]["metadata"]["provider_error"]["message"].as_str());
    let message = value["errors"]
        .as_array()
        .and_then(|errors| errors.first())
        .and_then(|error| error["message"].as_str())
        .or(openrouter_raw)
        .or_else(|| value["error"]["message"].as_str())
        .or_else(|| value["error"].as_str())
        .or_else(|| value["message"].as_str())
        .unwrap_or("");
    let mut compact = message.split_whitespace().collect::<Vec<_>>().join(" ");
    while let Some(rest) = compact.strip_prefix("AiError: ") {
        compact = rest.to_string();
    }
    if compact.ends_with(')') {
        if let Some(start) = compact.rfind('(') {
            let id = &compact[start + 1..compact.len() - 1];
            if id.len() == 36 && id.bytes().all(|b| b.is_ascii_hexdigit() || b == b'-') {
                compact.truncate(start);
                compact = compact.trim_end().to_string();
            }
        }
    }
    let without_urls = compact
        .split_whitespace()
        .filter(|part| !part.starts_with("http://") && !part.starts_with("https://"))
        .collect::<Vec<_>>()
        .join(" ");
    if !without_urls.is_empty() {
        compact = without_urls.trim_end_matches(':').to_string();
    }
    if let Some(field) = rejected_tool_parameter(&value) {
        if compact.is_empty() {
            compact = format!("Unsupported parameter: {field}");
        } else if !compact.contains(field) {
            compact = format!("{field}: {compact}");
        }
    }
    if compact.is_empty() {
        return String::new();
    }
    if compact.chars().count() > 180 {
        let mut clipped: String = compact.chars().take(176).collect();
        if let Some(space) = clipped.rfind(' ') {
            clipped.truncate(space);
        }
        compact = clipped.trim_end().to_string() + "…";
    }
    format!(": {compact}")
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
        let expected = if cloud == Cloud::Anthropic {
            Api::Anthropic
        } else {
            Api::OpenAi
        };
        if self.api != expected || self.port != 0 {
            return Err("Cloud providers must use their own API shape on port 0".into());
        }
        if self.token.trim().is_empty() {
            return Err("Connect a session key for this cloud provider".into());
        }
        Ok(Some(match cloud {
            Cloud::Gemini => "https://generativelanguage.googleapis.com/v1beta/openai".into(),
            Cloud::Openrouter => "https://openrouter.ai/api/v1".into(),
            Cloud::Openai => std::env::var("GROVE_TEST_OPENAI_BASE")
                .unwrap_or_else(|_| "https://api.openai.com/v1".into()),
            Cloud::Anthropic => std::env::var("GROVE_TEST_ANTHROPIC_BASE")
                .unwrap_or_else(|_| "https://api.anthropic.com/v1".into()),
            Cloud::Cloudflare => {
                let id = &self.account_id;
                if id.len() != 32 || !id.bytes().all(|b| b.is_ascii_hexdigit()) {
                    return Err("Enter a 32-digit hexadecimal Cloudflare Account ID".into());
                }
                format!("https://api.cloudflare.com/client/v4/accounts/{id}/ai")
            }
        }))
    }

    fn authenticate<T>(&self, request: ureq::RequestBuilder<T>) -> ureq::RequestBuilder<T> {
        if self.cloud == Some(Cloud::Anthropic) {
            request
                .header("x-api-key", self.token.trim())
                .header("anthropic-version", "2023-06-01")
        } else {
            request.header("Authorization", format!("Bearer {}", self.token.trim()))
        }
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
        let host = match self.host.trim() {
            "" => "127.0.0.1",
            host if host
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b == b'.' || b == b'-') =>
            {
                host
            }
            _ => return Err("Enter the server address as a host name or IP address".into()),
        };
        Ok(format!("http://{host}:{}{path}", self.port))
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
                Api::OpenAi | Api::Anthropic => ("/v1/models", "data", "id"),
            }
        };
        let cloud = self.is_cloud();
        let mut request = agent(5).get(self.url(path)?);
        if cloud {
            request = self.authenticate(request);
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
        let models: Vec<Model> = entries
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
        Ok(models)
    }

    /// Capability-rich lookup for the model picker. Runtime `details` stays
    /// cheap/static for cloud providers because the worker calls it before
    /// every generation; OpenRouter's per-model tool support only exists in
    /// the catalog, so selection-time lookup must consult that catalog.
    pub fn lookup_details(&self, id: &str) -> Result<Model> {
        if self.cloud.is_some() {
            return self
                .models()?
                .into_iter()
                .find(|model| model.id == id)
                .ok_or("Selected model is no longer listed".into());
        }
        let mut model = self.details(id)?;
        if self.cloud.is_none() && self.api == Api::OpenAi && model.vision.is_none() {
            // Selection UI needs a real answer, but generation must not pay a
            // probe on every worker process. Probe only this explicit lookup.
            model.vision = self.probe_vision(&model.id);
        }
        Ok(model)
    }

    pub fn details_for_generation(
        &self,
        id: &str,
        images: bool,
        known_vision: Option<bool>,
    ) -> Result<Model> {
        let mut model = self.details(id)?;
        if images && self.cloud.is_none() && self.api == Api::OpenAi && model.vision.is_none() {
            model.vision = known_vision.or_else(|| self.probe_vision(&model.id));
        }
        Ok(model)
    }

    pub fn details(&self, id: &str) -> Result<Model> {
        if let Some(cloud) = self.cloud {
            self.cloud_base()?;
            let id = cloud_model_id(cloud, id).ok_or("Selected cloud model is not allowed")?;
            return Ok(Model {
                id,
                options: vec![],
                vision: None,
                tools: None,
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
            Api::OpenAi | Api::Anthropic => self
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

    fn probe_vision(&self, id: &str) -> Option<bool> {
        const PIXEL: &str = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==";
        let body = json!({
            "model": id,
            "max_tokens": 1,
            "messages": [{"role":"user","content":[
                {"type":"text","text":"hi"},
                {"type":"image_url","image_url":{"url":PIXEL}}
            ]}]
        });
        let url = self.url("/v1/chat/completions").ok()?;
        match agent(8).post(url).send_json(body) {
            Ok(_) => Some(true),
            Err(ureq::Error::StatusCode(_)) => Some(false),
            Err(_) => Some(false),
        }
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
            Api::OpenAi | Api::Anthropic => data["supported_reasoning_efforts"]
                .as_array()
                .or_else(|| data["reasoning_efforts"].as_array()),
        };
        let options = if self.cloud == Some(Cloud::Cloudflare) {
            if cf_property(data, "reasoning") {
                vec![json!(false), json!(true)]
            } else {
                vec![]
            }
        } else if self.cloud.is_some() {
            // Cloud catalogs rarely say which efforts a model takes; an
            // unsupported choice surfaces the provider's own error.
            vec![json!("low"), json!("medium"), json!("high")]
        } else {
            let advertised: Vec<Value> = values
                .into_iter()
                .flatten()
                .filter(|v| {
                    (self.api == Api::Ollama && v.is_boolean())
                        || v.as_str().is_some_and(|s| !s.is_empty() && s.len() <= 32)
                })
                .cloned()
                .collect();
            // Plain OpenAI-compatible servers (TensorRT-LLM, vLLM and friends)
            // publish bare catalog entries with no reasoning metadata, yet most
            // of them gate thinking through the chat template. Offer a plain
            // on/off rather than no control at all — see request() for how the
            // boolean is put on the wire.
            if advertised.is_empty() && self.api == Api::OpenAi {
                vec![json!(false), json!(true)]
            } else {
                advertised
            }
        };
        // OpenRouter and some local compatible gateways publish per-endpoint
        // capabilities. A listed model can lack a feature its family supports.
        // Missing metadata leaves the normal picker probe / JSON fallback intact.
        let (vision, tools) = match (self.cloud, &self.api) {
            (None | Some(Cloud::Openrouter), Api::OpenAi) => {
                let vision = data["architecture"]["input_modalities"]
                    .as_array()
                    .or_else(|| data["input_modalities"].as_array())
                    .map(|inputs| inputs.iter().any(|input| input == "image"))
                    .or_else(|| caps.map(|c| c.contains(&json!("vision"))));
                let tools = data["supported_parameters"]
                    .as_array()
                    .map(|params| params.iter().any(|param| param == "tools"))
                    .or_else(|| caps.map(|c| c.contains(&json!("tools"))));
                (vision, tools)
            }
            (Some(Cloud::Cloudflare), _) => (
                Some(cf_property(data, "vision")),
                Some(cf_property(data, "function_calling")),
            ),
            (Some(_), _) => (None, None),
            (None, Api::Ollama) => (
                caps.map(|c| c.contains(&json!("vision"))),
                caps.map(|c| c.contains(&json!("tools"))),
            ),
            (None, Api::Anthropic) => (caps.map(|c| c.contains(&json!("vision"))), None),
        };
        Model {
            id: id.into(),
            options,
            vision,
            tools,
            unavailable: unavailable.into(),
        }
    }

    pub fn send(&self, body: &Value) -> Result<ureq::http::Response<ureq::Body>> {
        let path = match self.api {
            Api::Ollama => "/api/chat",
            Api::OpenAi => "/v1/chat/completions",
            Api::Anthropic => "/v1/messages",
        };
        let cloud = self.is_cloud();
        let mut request = stream_agent().post(self.url(path)?);
        if cloud {
            request = self.authenticate(request);
        }
        let mut response = match request.send_json(body) {
            Ok(response) => response,
            Err(error) => return cloud_result(Err(error), cloud),
        };
        let status = response.status();
        if status.is_success() {
            return Ok(response);
        }
        let detail = response
            .body_mut()
            .read_to_string()
            .ok()
            .map(|body| provider_error_detail(&body))
            .unwrap_or_default();
        if cloud {
            Err(format!("Cloud provider returned HTTP {status}{detail}").into())
        } else {
            Err(format!("HTTP status: {status}{detail}").into())
        }
    }
}

impl Model {
    pub fn id(&self) -> &str {
        &self.id
    }

    pub fn validate(&self, choice: &Value, images: bool) -> Result<()> {
        if !choice.is_null() && !self.options.is_empty() && !self.options.contains(choice) {
            return Err("Unsupported thinking option. Refresh the model settings.".into());
        }
        if images && self.vision == Some(false) {
            return Err("The selected model does not accept images.".into());
        }
        Ok(())
    }
}

#[cfg(test)]
pub(crate) mod tests {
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
    fn local_server_can_be_on_another_machine() {
        let local = provider(json!({"api":"openai","port":1234}));
        assert_eq!(
            local.url("/v1/models").unwrap(),
            "http://127.0.0.1:1234/v1/models"
        );
        let lan = provider(json!({"api":"openai","host":"192.168.1.20","port":1234}));
        assert_eq!(
            lan.url("/v1/models").unwrap(),
            "http://192.168.1.20:1234/v1/models"
        );
        let bad = provider(json!({"api":"openai","host":"evil.com/x?","port":1234}));
        assert!(bad.url("/v1/models").is_err());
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
    fn catalog_capabilities_follow_the_endpoint_even_for_unfamiliar_models() {
        let local = provider(json!({"api":"openai","port":12345}));
        let router =
            provider(json!({"api":"openai","cloud":"openrouter","port":0,"token":"secret"}));
        let catalog = json!({"data":[
            {"id":"vendor/new:free", "supported_parameters":["tools","temperature"],
             "architecture":{"input_modalities":["text","image"]}},
            {"id":"google/gemma-4-26b-a4b-it:free", "supported_parameters":["temperature"],
             "architecture":{"input_modalities":["text"]}},
            {"id":"vendor/plain:free"}
        ]});
        for endpoint in [local, router] {
            let models = endpoint.parse_models(&catalog, "data", "id").unwrap();
            assert_eq!(
                (models[0].tools, models[0].vision),
                (Some(true), Some(true))
            );
            assert_eq!(
                (models[1].tools, models[1].vision),
                (Some(false), Some(false))
            );
            assert_eq!((models[2].tools, models[2].vision), (None, None));
        }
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
    fn cloudflare_capabilities_come_from_the_catalog() {
        let sample = json!({"result":[
            {"name":"@cf/google/gemma-4-26b-a4b-it","properties":[
                {"property_id":"function_calling","value":"true"},
                {"property_id":"reasoning","value":"true"},
                {"property_id":"vision","value":"true"}]},
            {"name":"@cf/meta/llama-3.3-70b-instruct-fp8-fast","properties":[
                {"property_id":"function_calling","value":"true"}]}
        ]});
        let models = cloudflare()
            .parse_models(&sample, "result", "name")
            .unwrap();
        assert_eq!(
            (models[0].tools, models[0].vision),
            (Some(true), Some(true))
        );
        assert_eq!(models[0].options, vec![json!(false), json!(true)]);
        assert_eq!(
            (models[1].tools, models[1].vision),
            (Some(true), Some(false))
        );
        assert!(models[1].options.is_empty());
        assert_eq!(
            cloud_model_id(Cloud::Gemini, "models/gemini-2.5-flash").unwrap(),
            "gemini-2.5-flash"
        );
        assert!(cloud_model_id(Cloud::Openai, "text-embedding-3-large").is_none());
        assert!(cloud_model_id(Cloud::Openai, "gpt-3.5-turbo-instruct").is_none());
        assert!(cloud_model_id(Cloud::Openrouter, "vendor/model").is_none());
    }

    pub(crate) static ENV_LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());

    #[test]
    fn cloud_error_includes_provider_message() {
        use std::io::{Read, Write};
        let _guard = ENV_LOCK.lock().unwrap();
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        std::thread::spawn(move || {
            let (mut socket, _) = listener.accept().unwrap();
            socket
                .set_read_timeout(Some(std::time::Duration::from_millis(300)))
                .unwrap();
            let mut buffer = [0u8; 8192];
            let _ = socket.read(&mut buffer);
            let body = r#"{"errors":[{"message":"you have used up your daily free allocation of 10,000 neurons"}]}"#;
            let response = format!(
                "HTTP/1.1 429 Too Many Requests\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                body.len(),
                body
            );
            socket.write_all(response.as_bytes()).unwrap();
            socket.flush().unwrap();
        });
        std::env::set_var(
            "GROVE_TEST_OPENAI_BASE",
            format!("http://127.0.0.1:{port}/v1"),
        );
        let openai = provider(json!({"api":"openai","cloud":"openai","port":0,"token":"secret"}));
        let error = match openai.send(&json!({"model":"gpt-4o","messages":[]})) {
            Ok(_) => panic!("429 response must fail"),
            Err(error) => error.to_string(),
        };
        std::env::remove_var("GROVE_TEST_OPENAI_BASE");
        assert!(error.contains("HTTP 429"), "{error}");
        assert!(error.contains("daily free allocation"), "{error}");
        assert!(!error.contains("secret"), "{error}");
    }

    #[test]
    fn provider_error_detail_prefers_structured_messages() {
        let cloudflare = r#"{"errors":[{"message":"  first error\nnext line  "}]}"#;
        assert_eq!(provider_error_detail(cloudflare), ": first error next line");
        let quota = r#"{"errors":[{"message":"AiError: AiError: you have used up your daily free allocation of 10,000 neurons. (01234567-89ab-cdef-0123-456789abcdef)"}]}"#;
        assert_eq!(
            provider_error_detail(quota),
            ": you have used up your daily free allocation of 10,000 neurons."
        );
        let openrouter = r#"{"error":{"message":"rate limited upstream"}}"#;
        assert_eq!(provider_error_detail(openrouter), ": rate limited upstream");
        let ollama = r#"{"error":"model does not support tools"}"#;
        assert_eq!(
            provider_error_detail(ollama),
            ": model does not support tools"
        );
        let wrapped = r#"{"error":{"message":"Provider returned error","metadata":{"raw":"gemma free is temporarily rate-limited upstream"}}}"#;
        assert_eq!(
            provider_error_detail(wrapped),
            ": gemma free is temporarily rate-limited upstream"
        );
        let with_url = r#"{"error":{"message":"rate limited. Add your own provider key: https://example.com/very/long/path"}}"#;
        assert_eq!(
            provider_error_detail(with_url),
            ": rate limited. Add your own provider key"
        );
        assert_eq!(provider_error_detail("not json"), "");
    }

    #[test]
    fn openai_and_anthropic_urls_and_api_shapes() {
        let _guard = ENV_LOCK.lock().unwrap();
        let saved_openai = std::env::var("GROVE_TEST_OPENAI_BASE").ok();
        let saved_anthropic = std::env::var("GROVE_TEST_ANTHROPIC_BASE").ok();
        std::env::remove_var("GROVE_TEST_OPENAI_BASE");
        std::env::remove_var("GROVE_TEST_ANTHROPIC_BASE");
        let openai = provider(json!({"api":"openai","cloud":"openai","port":0,"token":"secret"}));
        assert_eq!(
            openai.url("/v1/models").unwrap(),
            "https://api.openai.com/v1/models"
        );
        assert_eq!(
            openai.url("/v1/chat/completions").unwrap(),
            "https://api.openai.com/v1/chat/completions"
        );
        let anthropic =
            provider(json!({"api":"anthropic","cloud":"anthropic","port":0,"token":"secret"}));
        std::env::remove_var("GROVE_TEST_ANTHROPIC_BASE");
        assert_eq!(
            anthropic.url("/v1/messages").unwrap(),
            "https://api.anthropic.com/v1/messages"
        );
        assert_eq!(
            anthropic.url("/v1/models").unwrap(),
            "https://api.anthropic.com/v1/models"
        );
        // anthropic cloud must use the anthropic api shape, openai cloud the openai one
        assert!(
            provider(json!({"api":"openai","cloud":"anthropic","port":0,"token":"x"}))
                .url("/v1/messages")
                .is_err()
        );
        assert!(
            provider(json!({"api":"anthropic","cloud":"openai","port":0,"token":"x"}))
                .url("/v1/models")
                .is_err()
        );
        match saved_openai {
            Some(value) => std::env::set_var("GROVE_TEST_OPENAI_BASE", value),
            None => std::env::remove_var("GROVE_TEST_OPENAI_BASE"),
        }
        match saved_anthropic {
            Some(value) => std::env::set_var("GROVE_TEST_ANTHROPIC_BASE", value),
            None => std::env::remove_var("GROVE_TEST_ANTHROPIC_BASE"),
        }
    }
}
