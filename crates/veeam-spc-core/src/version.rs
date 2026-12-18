use std::fmt;
use std::str::FromStr;

use crate::Error;
use crate::generated::{KNOWN_VERSIONS, SERVER_VERSIONS};

/// A VSPC REST API version, `major.minor[.patch]` (e.g. `3.6.1`). Every request declares it
/// in the `X-Client-Version` header; the path prefix stays `/api/v3` for all of them.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct ApiVersion {
    pub major: u16,
    pub minor: u16,
    pub patch: u16,
}

impl ApiVersion {
    pub const fn new(major: u16, minor: u16, patch: u16) -> Self {
        Self {
            major,
            minor,
            patch,
        }
    }

    /// The oldest version this build knows: what the client declares before it has asked
    /// the server which version it runs.
    pub fn oldest() -> Self {
        *KNOWN_VERSIONS.first().expect("at least one spec")
    }

    /// The newest version this build knows.
    pub fn latest() -> Self {
        *KNOWN_VERSIONS.last().expect("at least one spec")
    }

    /// The API version a console release serves, from its `serverVersion` (e.g.
    /// `9.2.0.32907`). A console newer than every known release gets the newest API this
    /// build knows; one older than the oldest is unsupported (`None`).
    pub fn for_server(server_version: &str) -> Option<Self> {
        let mut parts = server_version.trim().split('.');
        let major: u16 = parts.next()?.parse().ok()?;
        let minor: u16 = parts.next().unwrap_or("0").parse().ok()?;
        SERVER_VERSIONS
            .iter()
            .rev()
            .find(|(release, _)| *release <= (major, minor))
            .map(|(_, api)| *api)
    }
}

impl fmt::Display for ApiVersion {
    /// `3.6` when the patch is zero, `3.6.1` otherwise: the way Veeam writes them.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        if self.patch == 0 {
            write!(f, "{}.{}", self.major, self.minor)
        } else {
            write!(f, "{}.{}.{}", self.major, self.minor, self.patch)
        }
    }
}

impl FromStr for ApiVersion {
    type Err = Error;

    /// Accepts `3.6`, `3.6.1`, `v3.6.1` or `V3.6`.
    fn from_str(s: &str) -> Result<Self, Error> {
        let bad = || Error::Config(format!("not an API version: {s:?} (expected e.g. 3.6.1)"));
        let t = s.trim();
        let t = t.strip_prefix(['v', 'V']).unwrap_or(t);
        let mut parts = t.split('.');
        let mut next = |required: bool| -> Result<u16, Error> {
            match parts.next() {
                Some(p) => p.parse().map_err(|_| bad()),
                None if required => Err(bad()),
                None => Ok(0),
            }
        };
        let v = Self::new(next(true)?, next(true)?, next(false)?);
        if parts.next().is_some() {
            return Err(bad());
        }
        Ok(v)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_and_displays() {
        assert_eq!(
            "3.6".parse::<ApiVersion>().unwrap(),
            ApiVersion::new(3, 6, 0)
        );
        assert_eq!(
            " v3.6.1 ".parse::<ApiVersion>().unwrap(),
            ApiVersion::new(3, 6, 1)
        );
        assert_eq!(
            "V3.6.0".parse::<ApiVersion>().unwrap(),
            ApiVersion::new(3, 6, 0)
        );
        assert_eq!(ApiVersion::new(3, 6, 0).to_string(), "3.6");
        assert_eq!(ApiVersion::new(3, 5, 1).to_string(), "3.5.1");
        assert!("3".parse::<ApiVersion>().is_err());
        assert!("3.6.1.2".parse::<ApiVersion>().is_err());
        assert!("3.6-rev1".parse::<ApiVersion>().is_err());
        assert!(ApiVersion::new(3, 6, 0) < ApiVersion::new(3, 6, 1));
        assert!(ApiVersion::new(3, 6, 2) < ApiVersion::new(3, 7, 0));
    }

    #[test]
    fn maps_console_releases() {
        assert_eq!(
            ApiVersion::for_server("8.1.0.21377"),
            Some(ApiVersion::new(3, 5, 1))
        );
        assert_eq!(
            ApiVersion::for_server("9.2.0.32907"),
            Some(ApiVersion::new(3, 6, 2))
        );
        assert_eq!(
            ApiVersion::for_server("9.3"),
            Some(ApiVersion::new(3, 7, 0))
        );
        // Newer than the table: the newest API this build knows.
        assert_eq!(
            ApiVersion::for_server("10.0.0.1"),
            Some(ApiVersion::latest())
        );
        assert_eq!(ApiVersion::for_server("8.0.0.1"), None);
        assert_eq!(ApiVersion::for_server("junk"), None);
    }
}
