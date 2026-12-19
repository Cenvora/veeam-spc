/// Everything the core can fail with. The bindings map these onto their own error types.
#[derive(Debug, thiserror::Error)]
pub enum Error {
    #[error("invalid configuration: {0}")]
    Config(String),
    #[error("unknown operation {0:?}")]
    UnknownOperation(String),
    #[error("{op} does not accept parameter {param:?}")]
    UnknownParam { op: &'static str, param: String },
    #[error("{op} is missing required {what}")]
    MissingArgument { op: &'static str, what: String },
    #[error("{what} needs API {since} or later; this server speaks {server}")]
    NotInVersion {
        what: String,
        since: String,
        server: String,
    },
    #[error("{0} is not supported by this prototype yet")]
    Unsupported(String),
    #[error("could not detect the server's API version: {0}")]
    VersionDetection(String),
    #[error("authentication failed ({status}): {message}")]
    Auth { status: u16, message: String },
    /// The server refused a token it issued moments earlier (HTTP 401 after a fresh login).
    #[error("session rejected after a fresh login: {message}")]
    Session { message: String },
    #[error("HTTP {status} {code}: {message}")]
    Api {
        status: u16,
        code: String,
        message: String,
        /// The response body as JSON, when it was JSON (VSPC's envelope, with `errors`).
        body: Option<serde_json::Value>,
    },
    #[error("response body exceeds the {0}-byte limit")]
    TooLarge(u64),
    #[error("transport error: {0}")]
    Transport(#[from] reqwest::Error),
    #[error("invalid JSON: {0}")]
    Json(#[from] serde_json::Error),
}

impl Error {
    pub fn status(&self) -> Option<u16> {
        match self {
            Error::Auth { status, .. } | Error::Api { status, .. } => Some(*status),
            Error::Session { .. } => Some(401),
            Error::Transport(e) => e.status().map(|s| s.as_u16()),
            _ => None,
        }
    }
}
