//! omniObserver. Only its version is there yet.

use std::process::ExitCode;

fn main() -> ExitCode {
    if std::env::args().skip(1).eq(["--version"]) {
        println!("omniObserver {}", env!("CARGO_PKG_VERSION"));
        return ExitCode::SUCCESS;
    }
    eprintln!("omniObserver cannot do anything yet. Ask for its --version.");
    ExitCode::from(2)
}
