//! omniSupervisor: runs one command in one container for omniManager, and watches it.
//!
//! It is root in Linux and runs outside every container. It starts nothing without an order, and one
//! attempt at most once.

pub mod door;
pub mod engine;
pub mod list;
pub mod orders;
