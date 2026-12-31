//! omniSupervisor. It cannot be started as a service yet.

use std::env;
use std::os::unix::process::CommandExt;
use std::process::{Command, ExitCode};
use std::thread;
use std::time::Duration;

use supervisor::sandbox::GO;

fn main() -> ExitCode {
    let mut words = env::args_os().skip(1);
    match words.next().as_deref().and_then(|word| word.to_str()) {
        Some("--version") if words.next().is_none() => {
            println!("omniSupervisor {}", env!("CARGO_PKG_VERSION"));
            ExitCode::SUCCESS
        }
        Some("wait") => match words.next() {
            Some(program) => wait(Command::new(program).args(words)),
            None => ExitCode::from(2),
        },
        _ => {
            eprintln!("omniSupervisor cannot do anything by itself yet. Ask for its --version.");
            ExitCode::from(2)
        }
    }
}

/// The first program in the container. It waits until omniSupervisor has read the limits, and then
/// becomes the command. The file appears beside this program, in a folder that only root outside the
/// container can change.
fn wait(command: &mut Command) -> ExitCode {
    let Ok(own) = env::current_exe() else {
        eprintln!("the command cannot be started: this program does not find itself");
        return ExitCode::from(127);
    };
    let go = own.with_file_name(GO);
    while !go.exists() {
        thread::sleep(Duration::from_millis(5));
    }
    eprintln!("the command cannot be started: {}", command.exec());
    ExitCode::from(127)
}
