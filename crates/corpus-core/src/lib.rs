//! Engine core behind `corpus index` and `corpus serve`.

pub mod abstain;
pub mod chunk;
pub mod compare;
pub mod deps;
pub mod doc_kind;
pub mod embed;
pub mod format;
pub mod fusion;
pub mod git;
pub mod grep;
pub mod index;
pub mod licence;
pub mod read;
pub mod rerank;
pub mod secrets;
pub mod shards;
pub mod store;
pub mod symbols;
pub mod terms;
pub mod usage;
pub mod walk;

/// The engine version, single-sourced from the workspace `Cargo.toml`.
pub const VERSION: &str = env!("CARGO_PKG_VERSION");
