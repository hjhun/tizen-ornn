use std::{io, process::Command};
use url::Url;

#[derive(serde::Deserialize)]
pub struct BuildSource {
    pub repository: String,
    #[serde(rename = "snapshot")]
    pub release: String,
    pub profile: Option<String>,
}

fn invalid(message: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidInput, message)
}

pub(crate) fn dated(id: &str) -> bool {
    let Some(stamp) = id.strip_prefix("tizen-10.1-unified_") else {
        return false;
    };
    let Some((day, time)) = stamp.split_once('.') else {
        return false;
    };
    day.len() == 8 && time.len() == 6 && day.bytes().chain(time.bytes()).all(|b| b.is_ascii_digit())
}

/// Server-side aliases whose build.xml names the dated snapshot they point to.
pub(crate) fn alias(id: &str) -> bool {
    matches!(id, "latest" | "reference")
}

/// Accept build.xml's ID when it is dated and matches the requested release.
fn identifies(release: &str, id: &str) -> bool {
    dated(id) && (alias(release) || id == release)
}

impl BuildSource {
    pub fn resolve(input: &str, proxy: &tizen_ornn::proxy::BuildProxy) -> io::Result<Self> {
        let (root, release, profile) = Self::locate(input)?;
        let metadata = root
            .join(&format!("Tizen-10.1-Unified/{release}/build.xml"))
            .map_err(io::Error::other)?;
        let curl = if cfg!(windows) { "curl.exe" } else { "curl" };
        let mut command = Command::new(curl);
        proxy.apply(&mut command);
        let output = command
            .args([
                "--disable",
                "-fsSL",
                "--proto",
                "=https",
                "--proto-redir",
                "=https",
                "--max-time",
                "60",
                "--max-filesize",
                "4194304",
                "--",
                metadata.as_str(),
            ])
            .output()?;
        if !output.status.success() {
            return Err(io::Error::other(format!(
                "Could not read {metadata}: {}",
                String::from_utf8_lossy(&output.stderr).trim()
            )));
        }
        let xml = std::str::from_utf8(&output.stdout).map_err(io::Error::other)?;
        let doc = roxmltree::Document::parse(xml).map_err(io::Error::other)?;
        let id = doc
            .root_element()
            .children()
            .find(|n| n.has_tag_name("id"))
            .and_then(|n| n.text())
            .unwrap_or("")
            .trim();
        if !identifies(&release, id) {
            return Err(invalid(
                "build.xml does not identify the requested Tizen 10.1 Unified snapshot.",
            ));
        }
        Ok(Self {
            repository: root.to_string(),
            release: id.to_owned(),
            profile,
        })
    }

    /// Split a snapshot URL into the repository root, the requested release
    /// (a dated ID or an alias) and the optional emulator profile.
    fn locate(input: &str) -> io::Result<(Url, String, Option<String>)> {
        let url =
            Url::parse(input).map_err(|_| invalid("Enter a full HTTPS Tizen snapshot URL."))?;
        if url.scheme() != "https"
            || url.host().is_none()
            || !url.username().is_empty()
            || url.password().is_some()
            || url.query().is_some()
            || url.fragment().is_some()
            || input.chars().any(|c| c.is_whitespace() || c.is_control())
        {
            return Err(invalid(
                "Use an HTTPS snapshot URL without credentials, a query, or a fragment.",
            ));
        }
        let path = url.path().trim_end_matches('/');
        let mut root = url.clone();
        // A bare repository root follows the Tizen reference snapshot.
        let mut release = "reference";
        let mut profile = None;
        if let Some((base, tail)) = path.split_once("/Tizen-10.1-Unified/") {
            root.set_path(&format!("{base}/"));
            let (id, suffix) = tail.split_once('/').unwrap_or((tail, ""));
            if !(dated(id) || alias(id)) {
                return Err(invalid(
                    "Expected a dated Unified snapshot, latest, or reference.",
                ));
            }
            if !suffix.is_empty() && suffix != "build.xml" {
                let mut parts = suffix.split('/');
                let (Some("images"), Some("emulator"), Some(name)) =
                    (parts.next(), parts.next(), parts.next())
                else {
                    return Err(invalid("Choose an x86_64 emulator image profile."));
                };
                if name.is_empty()
                    || name.len() > 100
                    || !name
                        .bytes()
                        .all(|c| c.is_ascii_alphanumeric() || c == b'-' || c == b'_')
                {
                    return Err(invalid("Invalid emulator profile name."));
                }
                if let Some(file) = parts.next() {
                    let stem = format!("{id}_{name}.");
                    if !matches!(
                        file.strip_prefix(&stem),
                        Some("ks" | "packages" | "xml" | "tar.gz")
                    ) || parts.next().is_some()
                    {
                        return Err(invalid(
                            "Expected the selected profile's image or recipe URL.",
                        ));
                    }
                }
                profile = Some(name.to_owned());
            }
            release = id;
        } else {
            root.set_path(&format!(
                "{}/",
                path.strip_suffix("/Tizen-10.1-Unified").unwrap_or(path)
            ));
        }
        Ok((root, release.to_owned(), profile))
    }

    pub fn config(&self) -> String {
        let mut config = format!(
            "repository = {}\nsnapshot = {}\n",
            serde_json::json!(self.repository),
            serde_json::json!(self.release)
        );
        if let Some(profile) = &self.profile {
            config.push_str(&format!("profile = {}\n", serde_json::json!(profile)));
        }
        config
    }
}

pub fn validate_name(name: &str) -> io::Result<()> {
    // Windows reserves device names even when followed by an extension.
    let upper = name
        .split('.')
        .next()
        .unwrap_or_default()
        .to_ascii_uppercase();
    if name.is_empty()
        || name.len() > 64
        || name.starts_with('.')
        || name.ends_with('.')
        || !name
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'_' | b'-' | b'.'))
        || matches!(upper.as_str(), "CON" | "PRN" | "AUX" | "NUL")
        || (upper.len() == 4
            && (upper.starts_with("COM") || upper.starts_with("LPT"))
            && upper.as_bytes()[3].is_ascii_digit())
    {
        return Err(invalid(
            "Use 1–64 letters, digits, hyphens, underscores or interior dots. Windows device names are reserved.",
        ));
    }
    Ok(())
}

#[cfg(test)]
mod source_tests {
    use super::{identifies, BuildSource};

    const ROOT: &str = "https://download.tizen.org/snapshots/TIZEN/Tizen-10.1/";
    const DATED: &str = "tizen-10.1-unified_20261129.214032";

    #[test]
    fn locates_reference_like_latest() {
        for alias in ["latest", "reference"] {
            for suffix in ["", "/", "/build.xml"] {
                let input = format!("{ROOT}Tizen-10.1-Unified/{alias}{suffix}");
                let (root, release, profile) = BuildSource::locate(&input).unwrap();
                assert_eq!((root.as_str(), release.as_str()), (ROOT, alias));
                assert_eq!(profile, None);
            }
            let input = format!(
                "{ROOT}Tizen-10.1-Unified/{alias}/images/emulator/tizen-headed-emulator64-wayland/"
            );
            let (_, release, profile) = BuildSource::locate(&input).unwrap();
            assert_eq!(release, alias);
            assert_eq!(profile.as_deref(), Some("tizen-headed-emulator64-wayland"));
        }
        let (_, release, _) = BuildSource::locate(ROOT).unwrap();
        assert_eq!(release, "reference");
        for input in [
            format!("{ROOT}Tizen-10.1-Unified/stable/"),
            format!("{ROOT}Tizen-10.1-Unified/Reference/"),
        ] {
            assert!(BuildSource::locate(&input).is_err(), "{input}");
        }
    }

    #[test]
    fn aliases_accept_only_a_dated_build_id() {
        assert!(identifies("reference", DATED));
        assert!(identifies("latest", DATED));
        assert!(identifies(DATED, DATED));
        assert!(!identifies("reference", "reference"));
        assert!(!identifies("reference", ""));
        assert!(!identifies(DATED, "tizen-10.1-unified_20261119.053314"));
    }

    #[test]
    fn config_keeps_the_resolved_dated_id() {
        let source = BuildSource {
            repository: ROOT.into(),
            release: DATED.into(),
            profile: None,
        };
        assert_eq!(
            source.config(),
            format!("repository = \"{ROOT}\"\nsnapshot = \"{DATED}\"\n")
        );
    }
}

#[cfg(test)]
mod name_tests {
    use super::validate_name;

    #[test]
    fn accepts_snapshot_names_and_rejects_reserved_paths() {
        for name in ["tizen-10.1-unified_20261119.053314", "tizen-10-1-dev"] {
            assert!(validate_name(name).is_ok(), "{name}");
        }
        for name in [
            ".",
            "..",
            ".hidden",
            "trailing.",
            "con.img",
            "LPT1.dev",
            "../other",
        ] {
            assert!(validate_name(name).is_err(), "{name}");
        }
    }
}
