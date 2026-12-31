//! The sign of life of each part of omniSupervisor.
//!
//! Every step that ends by itself within a few seconds gives one. So a part that gives none for a
//! long time does not work slowly, it is stuck, and then the whole program has to start again.

use std::cell::RefCell;
use std::sync::{Arc, Mutex, PoisonError, Weak};
use std::time::{Duration, Instant};

struct One {
    name: &'static str,
    last: Mutex<Instant>,
}

/// All parts that work at the moment.
#[derive(Default)]
pub struct Life(Mutex<Vec<Weak<One>>>);

/// A part that works in this thread, until this is dropped.
pub struct Part(#[expect(dead_code, reason = "it lives as long as the part")] Arc<One>);

thread_local! {
    static HERE: RefCell<Weak<One>> = const { RefCell::new(Weak::new()) };
}

impl Life {
    /// From now on this thread has to give a sign again and again.
    pub fn part(&self, name: &'static str) -> Part {
        let one = Arc::new(One { name, last: Mutex::new(Instant::now()) });
        let mut parts = self.0.lock().unwrap_or_else(PoisonError::into_inner);
        parts.retain(|part| part.strong_count() > 0);
        parts.push(Arc::downgrade(&one));
        HERE.set(Arc::downgrade(&one));
        Part(one)
    }

    /// The part that has been silent for the longest time.
    pub fn most_silent(&self) -> Option<(&'static str, Duration)> {
        let parts = self.0.lock().unwrap_or_else(PoisonError::into_inner);
        let since = |one: Arc<One>| (one.name, one.last.lock().unwrap_or_else(PoisonError::into_inner).elapsed());
        parts.iter().filter_map(Weak::upgrade).map(since).max_by_key(|(_, since)| *since)
    }
}

/// The part in this thread is alive. Elsewhere this does nothing.
pub fn sign() {
    if let Some(one) = HERE.with_borrow(Weak::upgrade) {
        *one.last.lock().unwrap_or_else(PoisonError::into_inner) = Instant::now();
    }
}
