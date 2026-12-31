//! omniSupervisor. Only its version is there yet.

use std::process::ExitCode;

fn main() -> ExitCode {
    if std::env::args().skip(1).eq(["--version"]) {
        println!("omniSupervisor {}", env!("CARGO_PKG_VERSION"));
        return ExitCode::SUCCESS;
    }
    eprintln!("omniSupervisor cannot do anything yet. Ask for its --version.");
    ExitCode::from(2)
}
