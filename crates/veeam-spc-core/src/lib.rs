//! VSPC REST API core.
//!
//! One operation table, generated from every spec in `specs/`, serves every API version:
//! the client negotiates the server's version once and refuses operations or parameters
//! that version does not have. Language bindings (Python, Go) are thin layers over
//! [`Client::call`], which takes and returns JSON.

mod client;
mod discovery;
mod error;
#[rustfmt::skip]
mod generated;
mod operation;
mod version;

pub use client::{Client, Config, DEFAULT_MAX_RESPONSE_BYTES};
pub use discovery::{DEFAULT_PORTS, ProbeOptions, RestApiEndpoint, detect_rest_api};
pub use error::Error;
pub use generated::KNOWN_VERSIONS;
pub use operation::{BodyKind, Operation, Param, ParamLocation, ResponseKind, supports};
pub use serde_json::{Map, Value};
pub use version::ApiVersion;

pub type Result<T, E = Error> = std::result::Result<T, E>;
