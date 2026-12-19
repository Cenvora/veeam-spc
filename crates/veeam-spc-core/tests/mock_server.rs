//! Integration tests for `veeam_spc_core` against a mocked Veeam Service Provider Console.
//!
//! VSPC facts these tests pin down:
//!   * every operation lives under `base + "/api/v3" + path`; the API version travels in
//!     the `X-Client-Version` header, never in the path;
//!   * login is a form grant at `POST /api/v3/token`, refresh is the same endpoint with
//!     `grant_type=refresh_token`;
//!   * answers are the envelope `{"data": ..., "meta": {"pagingInfo": {...}}, "errors": []}`;
//!   * failures are `{"errors": [{"message", "type", "code"}]}`, except `/token`, which
//!     answers OAuth style `{"error", "error_description"}`;
//!   * there is no endpoint that revokes a session token, so `logout()` is local only.

use serde_json::{Map, Value, json};
use veeam_spc_core::{Client, Config, Error};
use wiremock::matchers::{body_string_contains, header, method, path, query_param};
use wiremock::{Mock, MockServer, ResponseTemplate};

/// The prefix every operation URL carries; no version in it.
const V3: &str = "/api/v3";

fn cfg(uri: &str, version: Option<&str>) -> Config {
    Config {
        base_url: uri.to_string(),
        username: "svc_account".to_string(),
        password: "s3cret".to_string(),
        api_key: None,
        api_version: version.map(str::to_string),
        verify_tls: false,
        ca_pem: None,
        timeout_secs: 30.0,
        follow_redirects: false,
        max_response_bytes: veeam_spc_core::DEFAULT_MAX_RESPONSE_BYTES,
    }
}

/// An API key replaces the password grant entirely.
fn key_cfg(uri: &str) -> Config {
    Config {
        api_key: Some("api-key-1".to_string()),
        ..cfg(uri, Some("3.6.2"))
    }
}

fn params(pairs: &[(&str, Value)]) -> Map<String, Value> {
    pairs
        .iter()
        .map(|(name, value)| ((*name).to_string(), value.clone()))
        .collect()
}

fn token_body(access: &str, refresh: &str) -> Value {
    json!({
        "access_token": access,
        "token_type": "bearer",
        "refresh_token": refresh,
        "expires_in": 3600
    })
}

/// A VSPC answer envelope. `total` is left out when the server does not report one.
fn envelope(data: Value, total: Option<u64>, count: u64, offset: u64) -> Value {
    let mut paging = json!({ "count": count, "offset": offset });
    if let Some(total) = total {
        paging["total"] = json!(total);
    }
    json!({ "data": data, "meta": { "pagingInfo": paging }, "errors": [] })
}

/// Every client starts with a password grant at `/api/v3/token`.
async fn mount_token(server: &MockServer, token: &str) {
    Mock::given(method("POST"))
        .and(path(format!("{V3}/token")))
        .respond_with(ResponseTemplate::new(200).set_body_json(token_body(token, "r1")))
        .expect(1..)
        .mount(server)
        .await;
}

async fn client(server: &MockServer, version: &str) -> Client {
    Client::connect(cfg(&server.uri(), Some(version)))
        .await
        .unwrap()
}

// ------------------------------------------------------------------ connect

#[tokio::test]
async fn connect_detects_the_api_version_from_about() {
    let server = MockServer::start().await;
    mount_token(&server, "t1").await;

    // Detection declares the oldest API version, which every console release accepts.
    Mock::given(method("GET"))
        .and(path(format!("{V3}/about")))
        .and(header("X-Client-Version", "3.5.1"))
        .and(header("authorization", "Bearer t1"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "data": { "serverVersion": "9.2.0.32907" },
            "meta": {},
            "errors": []
        })))
        .expect(1)
        .mount(&server)
        .await;

    let client = Client::connect(cfg(&server.uri(), None)).await.unwrap();
    assert_eq!(client.api_version().to_string(), "3.6.2");
}

#[tokio::test]
async fn connect_maps_a_newer_console_to_the_newest_api() {
    let server = MockServer::start().await;
    mount_token(&server, "t1").await;
    Mock::given(method("GET"))
        .and(path(format!("{V3}/about")))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "data": { "serverVersion": "10.0.0.1" }
        })))
        .expect(1)
        .mount(&server)
        .await;

    let client = Client::connect(cfg(&server.uri(), None)).await.unwrap();
    assert_eq!(client.api_version(), veeam_spc_core::ApiVersion::latest());
}

#[tokio::test]
async fn connect_rejects_a_console_older_than_the_oldest_release() {
    let server = MockServer::start().await;
    mount_token(&server, "t1").await;
    Mock::given(method("GET"))
        .and(path(format!("{V3}/about")))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "data": { "serverVersion": "8.0.0.15470" }
        })))
        .expect(1)
        .mount(&server)
        .await;

    let err = Client::connect(cfg(&server.uri(), None)).await.unwrap_err();
    assert!(matches!(err, Error::VersionDetection(_)), "got {err:?}");
}

#[tokio::test]
async fn login_posts_a_password_grant() {
    let server = MockServer::start().await;
    Mock::given(method("POST"))
        .and(path(format!("{V3}/token")))
        .and(header("content-type", "application/x-www-form-urlencoded"))
        .and(header("X-Client-Version", "3.6.2"))
        .and(body_string_contains("grant_type=password"))
        .and(body_string_contains("username=svc_account"))
        .and(body_string_contains("password=s3cret"))
        .respond_with(ResponseTemplate::new(200).set_body_json(token_body("t1", "r1")))
        .expect(1)
        .mount(&server)
        .await;
    client(&server, "3.6.2").await;
}

#[tokio::test]
async fn base_path_is_kept() {
    // A reverse proxy may publish the API under a sub-path.
    let server = MockServer::start().await;
    Mock::given(method("POST"))
        .and(path("/vspc/api/v3/token"))
        .respond_with(ResponseTemplate::new(200).set_body_json(token_body("t1", "r1")))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("GET"))
        .and(path("/vspc/api/v3/about"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "data": { "serverName": "vspc.example.com" },
            "errors": []
        })))
        .expect(1)
        .mount(&server)
        .await;

    let client = Client::connect(cfg(&format!("{}/vspc", server.uri()), Some("3.6.2")))
        .await
        .unwrap();
    let about = client
        .call("GetAboutInformation", &Map::new(), None)
        .await
        .unwrap();
    assert_eq!(about["data"]["serverName"], json!("vspc.example.com"));
}

// ------------------------------------------------------------------ calls

#[tokio::test]
async fn call_prefixes_api_v3_and_sends_bearer() {
    let server = MockServer::start().await;
    mount_token(&server, "t1").await;

    Mock::given(method("GET"))
        .and(path("/api/v3/organizations/companies/a%20b%2Fc"))
        .and(header("authorization", "Bearer t1"))
        .and(header("X-Client-Version", "3.6.2"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "data": { "companyUid": "a b/c", "name": "Contoso" },
            "errors": []
        })))
        .expect(1)
        .mount(&server)
        .await;

    let client = client(&server, "3.6.2").await;
    let company = client
        .call(
            "GetCompany",
            &params(&[("companyUid", json!("a b/c"))]),
            None,
        )
        .await
        .unwrap();
    assert_eq!(company["data"]["companyUid"], json!("a b/c"));
    assert_eq!(company["data"]["name"], json!("Contoso"));
}

#[tokio::test]
async fn snake_case_names_work() {
    let server = MockServer::start().await;
    mount_token(&server, "t1").await;

    Mock::given(method("GET"))
        .and(path(format!("{V3}/organizations/companies")))
        .and(query_param("filter", "name eq 'Contoso'"))
        .respond_with(ResponseTemplate::new(200).set_body_json(envelope(
            json!([{ "companyUid": "c1", "name": "Contoso" }]),
            Some(1),
            1,
            0,
        )))
        .expect(1)
        .mount(&server)
        .await;

    let client = client(&server, "3.6.2").await;
    let res = client
        .call(
            "get_companies",
            &params(&[("filter", json!("name eq 'Contoso'"))]),
            None,
        )
        .await
        .unwrap();
    assert!(res.to_string().contains("c1"), "unexpected body: {res}");
}

#[tokio::test]
async fn operations_follow_the_servers_version() {
    let server = MockServer::start().await;
    mount_token(&server, "t1").await;

    // Company permissions were dropped after API 3.5.1.
    let v362 = client(&server, "3.6.2").await;
    let err = v362
        .call(
            "GetCompanyPermissions",
            &params(&[("companyUid", json!("c1"))]),
            None,
        )
        .await
        .unwrap_err();
    assert!(matches!(err, Error::NotInVersion { .. }), "got {err:?}");

    // Active UI proxy sessions arrived in API 3.7.
    let err = v362
        .call("GetActiveUiProxySessions", &Map::new(), None)
        .await
        .unwrap_err();
    assert!(matches!(err, Error::NotInVersion { .. }), "got {err:?}");

    // Neither call reached the server: only the login did.
    assert_eq!(server.received_requests().await.unwrap().len(), 1);
}

#[tokio::test]
async fn unknown_op_and_param() {
    let server = MockServer::start().await;
    mount_token(&server, "t1").await;
    let client = client(&server, "3.6.2").await;

    let err = client.call("Nope", &Map::new(), None).await.unwrap_err();
    assert!(matches!(err, Error::UnknownOperation(_)), "got {err:?}");

    let err = client
        .call("GetCompanies", &params(&[("bogus", json!(1))]), None)
        .await
        .unwrap_err();
    assert!(matches!(err, Error::UnknownParam { .. }), "got {err:?}");
}

#[tokio::test]
async fn missing_path_argument() {
    let server = MockServer::start().await;
    mount_token(&server, "t1").await;
    let client = client(&server, "3.6.2").await;

    let err = client
        .call("GetCompany", &Map::new(), None)
        .await
        .unwrap_err();
    assert!(matches!(err, Error::MissingArgument { .. }), "got {err:?}");
}

#[tokio::test]
async fn missing_required_query_argument() {
    // `removeAllAgents` is mandatory on DELETE, so a delete cannot be sent by accident.
    let server = MockServer::start().await;
    mount_token(&server, "t1").await;
    let client = client(&server, "3.6.2").await;

    let err = client
        .call(
            "DeleteCompany",
            &params(&[("companyUid", json!("c1"))]),
            None,
        )
        .await
        .unwrap_err();
    match err {
        Error::MissingArgument { op, what } => {
            assert_eq!(op, "DeleteCompany");
            assert!(what.contains("remove_all_agents"), "got {what:?}");
        }
        other => panic!("expected Error::MissingArgument, got {other:?}"),
    }
    assert_eq!(server.received_requests().await.unwrap().len(), 1);
}

#[tokio::test]
async fn json_body_only_where_the_operation_takes_one() {
    let server = MockServer::start().await;
    mount_token(&server, "t1").await;
    Mock::given(method("POST"))
        .and(path(format!("{V3}/organizations/companies")))
        .and(header("content-type", "application/json"))
        .and(body_string_contains("\"name\":\"Contoso\""))
        .respond_with(ResponseTemplate::new(201).set_body_json(json!({
            "data": { "companyUid": "c-new" },
            "errors": []
        })))
        .expect(1)
        .mount(&server)
        .await;

    let client = client(&server, "3.6.2").await;
    let created = client
        .call(
            "CreateCompany",
            &Map::new(),
            Some(&json!({ "name": "Contoso" })),
        )
        .await
        .unwrap();
    assert_eq!(created["data"]["companyUid"], json!("c-new"));

    let err = client
        .call("GetAboutInformation", &Map::new(), Some(&json!({ "x": 1 })))
        .await
        .unwrap_err();
    assert!(matches!(err, Error::Config(_)), "got {err:?}");
}

#[tokio::test]
async fn error_envelope_is_parsed() {
    let server = MockServer::start().await;
    mount_token(&server, "t1").await;

    Mock::given(method("GET"))
        .and(path(format!("{V3}/organizations/companies/missing")))
        .respond_with(ResponseTemplate::new(404).set_body_json(json!({
            "data": null,
            "meta": {},
            "errors": [{ "message": "Company not found", "type": "error", "code": 1001 }]
        })))
        .expect(1)
        .mount(&server)
        .await;

    let client = client(&server, "3.6.2").await;
    let err = client
        .call(
            "GetCompany",
            &params(&[("companyUid", json!("missing"))]),
            None,
        )
        .await
        .unwrap_err();
    match err {
        Error::Api {
            status,
            code,
            message,
            ..
        } => {
            assert_eq!(status, 404);
            assert_eq!(code, "1001");
            assert_eq!(message, "Company not found");
        }
        other => panic!("expected Error::Api, got {other:?}"),
    }
}

// ------------------------------------------------------------------ paging

#[tokio::test]
async fn call_all_pages_until_total() {
    let server = MockServer::start().await;
    mount_token(&server, "t1").await;

    for (offset, items) in [
        ("0", json!([{ "companyUid": "p1" }, { "companyUid": "p2" }])),
        ("2", json!([{ "companyUid": "p3" }, { "companyUid": "p4" }])),
        ("4", json!([{ "companyUid": "p5" }])),
    ] {
        Mock::given(method("GET"))
            .and(path(format!("{V3}/organizations/companies")))
            .and(query_param("offset", offset))
            .and(query_param("limit", "2"))
            .respond_with(ResponseTemplate::new(200).set_body_json(envelope(
                items,
                Some(5),
                2,
                offset.parse().unwrap(),
            )))
            .expect(1)
            .mount(&server)
            .await;
    }

    let client = client(&server, "3.6.2").await;
    let items = client
        .call_all("GetCompanies", &params(&[("limit", json!(2))]))
        .await
        .unwrap();
    let uids: Vec<_> = items
        .iter()
        .map(|i| i["companyUid"].as_str().unwrap())
        .collect();
    assert_eq!(uids, ["p1", "p2", "p3", "p4", "p5"]);
}

#[tokio::test]
async fn call_all_stops_when_total_is_reached_on_a_full_page() {
    let server = MockServer::start().await;
    mount_token(&server, "t1").await;

    // Exactly one full page: no second request may follow.
    Mock::given(method("GET"))
        .and(path(format!("{V3}/organizations/companies")))
        .and(query_param("offset", "0"))
        .respond_with(ResponseTemplate::new(200).set_body_json(envelope(
            json!([{ "companyUid": "p1" }, { "companyUid": "p2" }]),
            Some(2),
            2,
            0,
        )))
        .expect(1)
        .mount(&server)
        .await;

    let client = client(&server, "3.6.2").await;
    let items = client
        .call_all("get_companies", &params(&[("limit", json!(2))]))
        .await
        .unwrap();
    assert_eq!(items.len(), 2);
}

#[tokio::test]
async fn call_all_without_total_stops_on_a_short_page() {
    let server = MockServer::start().await;
    mount_token(&server, "t1").await;

    for (offset, items) in [
        ("0", json!([{ "companyUid": "p1" }, { "companyUid": "p2" }])),
        ("2", json!([{ "companyUid": "p3" }])),
    ] {
        Mock::given(method("GET"))
            .and(path(format!("{V3}/organizations/companies")))
            .and(query_param("offset", offset))
            .respond_with(ResponseTemplate::new(200).set_body_json(envelope(
                items,
                None,
                2,
                offset.parse().unwrap(),
            )))
            .expect(1)
            .mount(&server)
            .await;
    }

    let client = client(&server, "3.6.2").await;
    let items = client
        .call_all("GetCompanies", &params(&[("limit", json!(2))]))
        .await
        .unwrap();
    assert_eq!(items.len(), 3);
}

#[tokio::test]
async fn call_all_refuses_an_unpaginated_operation() {
    let server = MockServer::start().await;
    mount_token(&server, "t1").await;
    let client = client(&server, "3.6.2").await;

    let err = client
        .call_all("GetCompany", &params(&[("companyUid", json!("c1"))]))
        .await
        .unwrap_err();
    assert!(matches!(err, Error::Config(_)), "got {err:?}");
    assert_eq!(server.received_requests().await.unwrap().len(), 1);
}

// ------------------------------------------------------------------ sessions

#[tokio::test]
async fn retry_on_401_refreshes() {
    let server = MockServer::start().await;

    Mock::given(method("POST"))
        .and(path(format!("{V3}/token")))
        .and(body_string_contains("grant_type=password"))
        .respond_with(ResponseTemplate::new(200).set_body_json(token_body("t1", "r1")))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("POST"))
        .and(path(format!("{V3}/token")))
        .and(body_string_contains("grant_type=refresh_token"))
        .and(body_string_contains("refresh_token=r1"))
        .respond_with(ResponseTemplate::new(200).set_body_json(token_body("t2", "r2")))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("GET"))
        .and(path(format!("{V3}/organizations/companies/c1")))
        .and(header("authorization", "Bearer t1"))
        .respond_with(ResponseTemplate::new(401))
        .up_to_n_times(1)
        .mount(&server)
        .await;
    Mock::given(method("GET"))
        .and(path(format!("{V3}/organizations/companies/c1")))
        .and(header("authorization", "Bearer t2"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "data": { "companyUid": "c1" },
            "errors": []
        })))
        .expect(1)
        .mount(&server)
        .await;

    let client = client(&server, "3.6.2").await;
    let company = client
        .call("GetCompany", &params(&[("companyUid", json!("c1"))]), None)
        .await
        .unwrap();
    assert_eq!(company["data"]["companyUid"], json!("c1"));
}

#[tokio::test]
async fn second_401_is_session_error() {
    let server = MockServer::start().await;
    mount_token(&server, "t1").await;
    Mock::given(method("GET"))
        .and(path(format!("{V3}/organizations/companies/c1")))
        .respond_with(ResponseTemplate::new(401).set_body_json(json!({
            "data": null,
            "meta": {},
            "errors": [{ "message": "session revoked", "type": "error", "code": 1003 }]
        })))
        .expect(2)
        .mount(&server)
        .await;

    let client = client(&server, "3.6.2").await;
    let err = client
        .call("GetCompany", &params(&[("companyUid", json!("c1"))]), None)
        .await
        .unwrap_err();
    assert!(
        matches!(&err, Error::Session { message } if message == "session revoked"),
        "got {err:?}"
    );
    assert_eq!(err.status(), Some(401));
}

#[tokio::test]
async fn bad_password_is_auth_error() {
    let server = MockServer::start().await;
    Mock::given(method("POST"))
        .and(path(format!("{V3}/token")))
        .respond_with(ResponseTemplate::new(400).set_body_json(json!({
            "error": "invalid_grant",
            "error_description": "The user name or password is incorrect."
        })))
        .expect(1)
        .mount(&server)
        .await;

    let err = Client::connect(cfg(&server.uri(), Some("3.6.2")))
        .await
        .unwrap_err();
    match err {
        Error::Auth { status, message } => {
            assert_eq!(status, 400);
            assert_eq!(message, "The user name or password is incorrect.");
        }
        other => panic!("expected Error::Auth, got {other:?}"),
    }
}

#[tokio::test]
async fn server_error_at_login_is_not_auth_error() {
    let server = MockServer::start().await;
    Mock::given(method("POST"))
        .and(path(format!("{V3}/token")))
        .respond_with(ResponseTemplate::new(503).set_body_json(json!({
            "errors": [{ "message": "Service Unavailable", "type": "error", "code": 503 }]
        })))
        .expect(1)
        .mount(&server)
        .await;

    let err = Client::connect(cfg(&server.uri(), Some("3.6.2")))
        .await
        .unwrap_err();
    assert!(matches!(err, Error::Api { status: 503, .. }), "got {err:?}");
}

/// A password grant for an MFA account answers 200 with an `mfa_token` and no access token.
#[tokio::test]
async fn mfa_answer_is_an_auth_error() {
    let server = MockServer::start().await;
    Mock::given(method("POST"))
        .and(path(format!("{V3}/token")))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "access_token": null,
            "mfa_token": "mfa-1",
            "token_type": "bearer",
            "expires_in": 3600
        })))
        .expect(1)
        .mount(&server)
        .await;

    let err = Client::connect(cfg(&server.uri(), Some("3.6.2")))
        .await
        .unwrap_err();
    match err {
        Error::Auth { status, message } => {
            assert_eq!(status, 200);
            assert!(message.contains("multi-factor"), "got {message:?}");
        }
        other => panic!("expected Error::Auth, got {other:?}"),
    }
}

#[tokio::test]
async fn api_key_skips_the_token_endpoint() {
    let server = MockServer::start().await;
    Mock::given(method("GET"))
        .and(path(format!("{V3}/about")))
        .and(header("authorization", "Bearer api-key-1"))
        .and(header("X-Client-Version", "3.6.2"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "data": { "serverVersion": "9.2.0.32907" },
            "errors": []
        })))
        .expect(1)
        .mount(&server)
        .await;

    let client = Client::connect(key_cfg(&server.uri())).await.unwrap();
    let about = client
        .call("GetAboutInformation", &Map::new(), None)
        .await
        .unwrap();
    assert_eq!(about["data"]["serverVersion"], json!("9.2.0.32907"));

    // The key is the only credential: no grant was ever posted.
    let requests = server.received_requests().await.unwrap();
    assert_eq!(requests.len(), 1);
    assert!(
        requests
            .iter()
            .all(|r| r.url.path() != format!("{V3}/token")),
        "unexpected token grant"
    );
}

#[tokio::test]
async fn api_key_401_is_not_retried() {
    let server = MockServer::start().await;
    Mock::given(method("GET"))
        .and(path(format!("{V3}/about")))
        .respond_with(ResponseTemplate::new(401).set_body_json(json!({
            "errors": [{ "message": "Invalid API key", "type": "error", "code": 1002 }]
        })))
        .expect(1)
        .mount(&server)
        .await;

    let client = Client::connect(key_cfg(&server.uri())).await.unwrap();
    let err = client
        .call("GetAboutInformation", &Map::new(), None)
        .await
        .unwrap_err();
    match err {
        Error::Auth { status, message } => {
            assert_eq!(status, 401);
            assert_eq!(message, "Invalid API key");
        }
        other => panic!("expected Error::Auth, got {other:?}"),
    }
    assert_eq!(server.received_requests().await.unwrap().len(), 1);
}

/// VSPC has no revoke endpoint: `logout()` only forgets the token, and the next call
/// logs in again.
#[tokio::test]
async fn logout_sends_nothing_and_logs_in_again() {
    let server = MockServer::start().await;
    mount_token(&server, "t1").await;
    Mock::given(method("GET"))
        .and(path(format!("{V3}/about")))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "data": { "serverVersion": "9.2.0.32907" },
            "errors": []
        })))
        .mount(&server)
        .await;

    let client = client(&server, "3.6.2").await;
    client.logout().await.unwrap();
    assert_eq!(server.received_requests().await.unwrap().len(), 1);

    client
        .call("GetAboutInformation", &Map::new(), None)
        .await
        .unwrap();
    let requests = server.received_requests().await.unwrap();
    assert_eq!(requests.len(), 3);
    assert_eq!(requests[1].url.path(), format!("{V3}/token"));
    assert_eq!(requests[2].url.path(), format!("{V3}/about"));
}

/// After a restart the server forgets refresh tokens; the client must log in again.
#[tokio::test]
async fn refused_refresh_falls_back_to_the_password() {
    let server = MockServer::start().await;
    Mock::given(method("POST"))
        .and(path(format!("{V3}/token")))
        .and(body_string_contains("grant_type=password"))
        .respond_with(ResponseTemplate::new(200).set_body_json(token_body("t1", "r1")))
        .up_to_n_times(1)
        .mount(&server)
        .await;
    Mock::given(method("POST"))
        .and(path(format!("{V3}/token")))
        .and(body_string_contains("grant_type=refresh_token"))
        .respond_with(ResponseTemplate::new(400).set_body_json(json!({
            "error": "invalid_grant", "error_description": "Refresh token is not valid"
        })))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("POST"))
        .and(path(format!("{V3}/token")))
        .and(body_string_contains("grant_type=password"))
        .respond_with(ResponseTemplate::new(200).set_body_json(token_body("t2", "r2")))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("GET"))
        .and(path(format!("{V3}/about")))
        .and(header("authorization", "Bearer t1"))
        .respond_with(ResponseTemplate::new(401))
        .mount(&server)
        .await;
    Mock::given(method("GET"))
        .and(path(format!("{V3}/about")))
        .and(header("authorization", "Bearer t2"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "data": { "serverName": "vspc.example.com" },
            "errors": []
        })))
        .expect(2)
        .mount(&server)
        .await;

    let client = client(&server, "3.6.2").await;
    for _ in 0..2 {
        let about = client
            .call("GetAboutInformation", &Map::new(), None)
            .await
            .unwrap();
        assert_eq!(about["data"]["serverName"], json!("vspc.example.com"));
    }
}

/// A failed login must not be retried by every queued call: repeated failures can trip
/// the server's lockout policy.
#[tokio::test]
async fn failed_login_pauses_further_token_posts() {
    let server = MockServer::start().await;
    Mock::given(method("POST"))
        .and(path(format!("{V3}/token")))
        .respond_with(ResponseTemplate::new(200).set_body_json(token_body("t1", "r1")))
        .up_to_n_times(1)
        .mount(&server)
        .await;
    Mock::given(method("POST"))
        .and(path(format!("{V3}/token")))
        .respond_with(ResponseTemplate::new(503))
        .expect(2)
        .mount(&server)
        .await;
    Mock::given(method("GET"))
        .and(path(format!("{V3}/about")))
        .respond_with(ResponseTemplate::new(401))
        .mount(&server)
        .await;

    let client = client(&server, "3.6.2").await;
    for _ in 0..5 {
        let err = client
            .call("GetAboutInformation", &Map::new(), None)
            .await
            .unwrap_err();
        assert!(!matches!(err, Error::Auth { .. }), "{err}");
    }
}

/// `date-time` (API 3.5.1) became `dateTime` (3.6+): one snake_case argument sends the
/// spelling the server's version expects.
#[tokio::test]
async fn renamed_param_follows_the_version() {
    for (version, wire) in [("3.5.1", "date-time"), ("3.7", "dateTime")] {
        let server = MockServer::start().await;
        mount_token(&server, "t1").await;
        Mock::given(method("POST"))
            .and(path(format!(
                "{V3}/infrastructure/backupServers/failoverplans/p1/start"
            )))
            .and(query_param(wire, "2026-01-01T00:00:00Z"))
            .respond_with(ResponseTemplate::new(200).set_body_json(json!({ "data": {} })))
            .expect(1)
            .mount(&server)
            .await;
        let client = client(&server, version).await;
        client
            .call(
                "StartBackupFailoverPlan",
                &params(&[
                    ("planUid", json!("p1")),
                    ("date_time", json!("2026-01-01T00:00:00Z")),
                ]),
                None,
            )
            .await
            .unwrap_or_else(|e| panic!("{version}: {e:?}"));
    }
}

#[tokio::test]
async fn required_query_param_only_enforced_where_it_exists() {
    // maintenanceMode is a required query param from 3.6; 3.5.1 has none.
    let server = MockServer::start().await;
    mount_token(&server, "t1").await;
    Mock::given(method("PUT"))
        .and(path(format!(
            "{V3}/infrastructure/sites/s1/maintenanceModeIsEnabled"
        )))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({ "data": {} })))
        .expect(1)
        .mount(&server)
        .await;
    let args = params(&[("siteUid", json!("s1"))]);
    let old = client(&server, "3.5.1").await;
    old.call("SetSiteMaintenanceMode", &args, None)
        .await
        .unwrap_or_else(|e| panic!("3.5.1: {e:?}"));
    let new = client(&server, "3.7").await;
    let err = new
        .call("SetSiteMaintenanceMode", &args, None)
        .await
        .unwrap_err();
    assert!(matches!(err, Error::MissingArgument { .. }), "got {err:?}");
}
