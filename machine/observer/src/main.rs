//! omniObserver. It exists in the combination test only.
//!
//!   omniobserver watch SOCKET FILE   follows the container engine and writes each start to the file
//!   omniobserver --version

use std::env;
use std::ffi::OsString;
use std::process::ExitCode;

fn main() -> ExitCode {
    let words: Vec<OsString> = env::args_os().skip(1).collect();
    match &words[..] {
        [word] if word == "--version" => {
            println!("omniObserver {}", env!("CARGO_PKG_VERSION"));
            ExitCode::SUCCESS
        }
        [word, socket, file] if word == "watch" => {
            // It comes back only with a fault. Linux then starts this program again.
            if let Err(fault) = observer::watch(socket.as_ref(), file.as_ref()) {
                eprintln!("omniObserver ends: {fault}");
            }
            ExitCode::FAILURE
        }
        _ => {
            eprintln!("omniObserver knows: watch SOCKET FILE, --version");
            ExitCode::from(2)
        }
    }
}
