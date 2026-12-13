//! The two channels used to communicate with the platform.
//!
//! - [`shell`]: the container webshell (WebSocket). Used for terminal interaction and as a fallback write path when the platform's HTTP write API is unavailable.
//! - Direct HTTP file transfers are performed by [`crate::fs::remote`] using reqwest directly, without going through this module.

use std::net::TcpStream;

use tungstenite::WebSocket;
use tungstenite::stream::MaybeTlsStream;

/// The webshell connection type: the platform only provides wss.
pub type Ws = WebSocket<MaybeTlsStream<TcpStream>>;

/// The platform's API validates the User-Agent, so we keep it consistent with a browser.
pub const FIREFOX_UA: &str =
    "Mozilla/5.0 (X11; Linux x86_64; rv:156.0) Gecko/20100101 Firefox/156.0";

pub mod shell;
