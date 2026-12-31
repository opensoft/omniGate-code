//! omniSupervisor: runs one command in one container for omniManager, and watches it.
//!
//! It is root in Linux and runs outside every container. It starts nothing without an order, and one
//! attempt at most once.

pub mod docker;
pub mod door;
pub mod engine;
pub mod life;
pub mod linux;
pub mod list;
pub mod orders;
pub mod real;
pub mod sandbox;
pub mod service;
pub mod slot;
pub mod used;
pub mod windows;
