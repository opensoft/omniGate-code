//! omniSupervisor.
//!
//!   omnisupervisor set-up --account NUMBER --harmless FILE   once for each machine
//!   omnisupervisor serve --account NUMBER   the system service
//!   omnisupervisor give                     one order from the standard input to that service
//!   omnisupervisor wait PROGRAM ...         in the container, before the command
//!   omnisupervisor --version
//!
//! FILE is a Windows program that only prints a line. omniSupervisor tries it after each start of
//! Linux, and it has to be refused.

use std::env;
use std::ffi::OsString;
use std::io::{self, Read, Write};
use std::os::unix::process::CommandExt;
use std::path::PathBuf;
use std::process::{self, Command, ExitCode};
use std::thread;
use std::time::Duration;

use supervisor::door;
use supervisor::sandbox::GO;
use supervisor::service::{self, Places, SILENT};

fn main() -> ExitCode {
    let words: Vec<OsString> = env::args_os().skip(1).collect();
    let plain: Vec<_> = words.iter().map(|word| word.to_str().unwrap_or_default()).collect();
    let done = match plain[..] {
        ["--version"] => {
            println!("omniSupervisor {}", env!("CARGO_PKG_VERSION"));
            Ok(())
        }
        ["wait", _, ..] => return wait(Command::new(&words[1]).args(&words[2..])),
        ["give"] => give(),
        ["set-up", "--account", number, "--harmless", _] => {
            account(number).and_then(|number| Places::usual(number).set_up(words[4].as_ref()))
        }
        ["serve", "--account", number] => account(number).and_then(serve),
        _ => {
            eprintln!(
                "omniSupervisor knows: set-up --account NUMBER --harmless FILE, serve --account NUMBER, give, --version"
            );
            return ExitCode::from(2);
        }
    };
    match done {
        Ok(()) => ExitCode::SUCCESS,
        Err(why) => {
            eprintln!("omniSupervisor: {why}");
            ExitCode::FAILURE
        }
    }
}

/// Root and the accounts of Linux itself never run a job.
fn account(number: &str) -> Result<u32, String> {
    number
        .parse()
        .ok()
        .filter(|number| *number >= 1000)
        .ok_or_else(|| "this is no number of a job's account".to_owned())
}

fn serve(account: u32) -> Result<(), String> {
    let places = Places::usual(account);
    let manager = env::var_os("NOTIFY_SOCKET").map(PathBuf::from);
    let program = places.program()?;
    let listener = door::open(&places.door).map_err(|fault| format!("{}: {fault}", places.door.display()))?;
    service::tell(manager.as_deref(), "READY=1");
    let alive = || service::tell(manager.as_deref(), "WATCHDOG=1");
    service::run(&program, &listener, SILENT, &alive, &|part| {
        eprintln!("omniSupervisor ends and starts again: {part} gave no sign of life");
        process::abort();
    });
    Ok(())
}

fn give() -> Result<(), String> {
    let mut raw = Vec::new();
    io::stdin().read_to_end(&mut raw).map_err(|fault| format!("the order cannot be read: {fault}"))?;
    // The place is the same for every account.
    let answer = door::give(&Places::usual(0).door, &raw).map_err(|fault| format!("no answer: {fault}"))?;
    io::stdout().write_all(&answer).map_err(|fault| format!("the answer cannot be handed on: {fault}"))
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
