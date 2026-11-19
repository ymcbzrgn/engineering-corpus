//! The line below which a search answers `no_strong_match`, calibrated on the index it guards.
//!
//! A fixed cosine line cannot follow an index: the nearest wrong chunk of a question the corpus does not answer sits
//! higher the more chunks and topics the index holds (the mean best cosine of 17 such questions: 0.775 on 3 of the
//! bake-off's repos, 0.797 on all 12, 0.831 on the 14-repo agent index), so the line that flagged 7 of 7 of the gate's
//! controls on the 12-repo index flagged 3 of 7 on the 14-repo one. The relative signals (gaps between the best and the
//! k-th cosine, a z-score) were measured and carry less than the level itself (AUC 0.55 to 0.87 against 0.97).
//!
//! So the line is moved by how far this index raises the best cosine of ten questions no code corpus answers: the line
//! `NO_MATCH_BELOW` that the bake-off calibrated, plus the median of the probes' best cosines on this index minus
//! their median on the bake-off index (`REFERENCE_MEDIAN`). On the bake-off index that is the shipped line, to the
//! fourth decimal. The median needs more than half of the probes to be answered before it moves far, and the shift is
//! clamped either way, so an index that really answers computer-science questions cannot silence the status.

use crate::embed::{NO_MATCH_BELOW, TextEmbedder};
use crate::index::IndexError;
use crate::store::Store;

/// Ten questions about generic computer-science topics that no indexed corpus is meant to answer: the training
/// no-answer queries of the bake-off (`eval/bakeoff_train_noanswer.toml`). The gate's 7 controls are not among
/// them, so they stay a held-out test of the line.
pub const PROBES: [&str; 10] = [
    "solve a sudoku puzzle with backtracking",
    "compute the Levenshtein edit distance between two strings",
    "run jobs on a schedule given as a crontab expression",
    "a physics engine with rigid-body collision detection",
    "the OAuth 2.0 authorization code flow with PKCE",
    "compute a fast Fourier transform of an audio signal",
    "parse a SQL SELECT statement into a syntax tree",
    "detect faces in a photo",
    "insert into and rebalance a red-black tree",
    "smooth noisy sensor readings with a Kalman filter",
];

/// The median of the probes' best cosines on the 12-repo bake-off index, where `NO_MATCH_BELOW` was calibrated
/// (measured 2026-11-12 on `data/`), so that index keeps the shipped line exactly.
pub const REFERENCE_MEDIAN: f32 = 0.79595;
/// The most the line may fall below `NO_MATCH_BELOW`: a small index answers fewer things from nearby.
pub const MAX_LOWERING: f32 = 0.05;
/// The most the line may rise above `NO_MATCH_BELOW`: past this the probes are answers, not misses.
pub const MAX_RAISING: f32 = 0.08;
/// The fewest probes with a best cosine that a calibration needs; with fewer the line stays `NO_MATCH_BELOW`.
pub const MIN_PROBES: usize = 5;

/// The line for an index whose probes' best cosines are `best`. Values that are not numbers are ignored; with fewer
/// than `MIN_PROBES` left (an empty index has none) the line is `NO_MATCH_BELOW`.
pub fn threshold_from(best: &[f32]) -> f32 {
    let mut found: Vec<f32> = best.iter().copied().filter(|b| b.is_finite()).collect();
    if found.len() < MIN_PROBES {
        return NO_MATCH_BELOW;
    }
    found.sort_by(f32::total_cmp);
    let middle = found.len() / 2;
    let median = if found.len().is_multiple_of(2) {
        (found[middle - 1] + found[middle]) / 2.0
    } else {
        found[middle]
    };
    NO_MATCH_BELOW + (median - REFERENCE_MEDIAN).clamp(-MAX_LOWERING, MAX_RAISING)
}

/// The line for the index in `store`: the probes embedded as queries, each one's best cosine over every chunk, and
/// `threshold_from` of those.
pub async fn calibrate(embedder: &mut impl TextEmbedder, store: &Store) -> Result<f32, IndexError> {
    let mut best = Vec::with_capacity(PROBES.len());
    for probe in PROBES {
        let vector = embedder.embed_query(probe)?;
        if let Some(hit) = store.nearest(&vector, 1, None, None).await?.first() {
            best.push(hit.score);
        }
    }
    Ok(threshold_from(&best))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn approx(left: f32, right: f32) -> bool {
        (left - right).abs() < 1e-5
    }

    #[test]
    fn the_probes_are_ten_distinct_questions() {
        let mut sorted = PROBES.to_vec();
        sorted.sort_unstable();
        sorted.dedup();
        assert_eq!(sorted.len(), 10);
        assert!(PROBES.iter().all(|probe| probe.split_whitespace().count() >= 4));
    }

    #[test]
    fn probes_at_the_reference_leave_the_calibrated_line() {
        let best = [REFERENCE_MEDIAN; 10];
        assert!(approx(threshold_from(&best), NO_MATCH_BELOW));
    }

    #[test]
    fn a_median_above_the_reference_raises_the_line_by_the_difference() {
        assert!(approx(
            threshold_from(&[REFERENCE_MEDIAN + 0.0230; 10]),
            NO_MATCH_BELOW + 0.0230
        ));
        assert!(approx(
            threshold_from(&[REFERENCE_MEDIAN - 0.0100; 10]),
            NO_MATCH_BELOW - 0.0100
        ));
    }

    #[test]
    fn the_median_of_an_even_count_is_the_mean_of_the_middle_two() {
        // Sorted: 0.7 0.8 0.8 0.9 0.9 1.0. The middle two are 0.8 and 0.9, so the median is 0.85.
        let best = [1.0, 0.7, 0.9, 0.8, 0.8, 0.9];
        assert!(approx(
            threshold_from(&best),
            NO_MATCH_BELOW + (0.85 - REFERENCE_MEDIAN)
        ));
    }

    #[test]
    fn the_median_of_an_odd_count_is_the_middle_value() {
        let best = [0.9, 0.7, 0.8, 0.85, 0.75];
        assert!(approx(threshold_from(&best), NO_MATCH_BELOW + (0.8 - REFERENCE_MEDIAN)));
    }

    #[test]
    fn a_minority_of_answered_probes_does_not_move_the_line() {
        // Four probes the index answers outright; the six others sit where the bake-off index has them.
        let mut best = vec![0.95; 4];
        best.extend([REFERENCE_MEDIAN; 6]);
        assert!(approx(threshold_from(&best), NO_MATCH_BELOW));
    }

    #[test]
    fn the_shift_is_clamped_both_ways() {
        assert!(approx(threshold_from(&[0.99; 10]), NO_MATCH_BELOW + MAX_RAISING));
        assert!(approx(threshold_from(&[0.40; 10]), NO_MATCH_BELOW - MAX_LOWERING));
    }

    #[test]
    fn too_few_probes_keep_the_calibrated_line() {
        assert!(approx(threshold_from(&[]), NO_MATCH_BELOW));
        assert!(approx(threshold_from(&[0.95; MIN_PROBES - 1]), NO_MATCH_BELOW));
        assert!(!approx(threshold_from(&[0.95; MIN_PROBES]), NO_MATCH_BELOW));
    }

    #[test]
    fn values_that_are_not_numbers_are_ignored() {
        let mut best = vec![REFERENCE_MEDIAN + 0.0230; 5];
        best.extend([f32::NAN, f32::INFINITY, f32::NEG_INFINITY]);
        assert!(approx(threshold_from(&best), NO_MATCH_BELOW + 0.0230));
        // Four numbers and four that are not: too few left.
        let mut few = vec![0.95; 4];
        few.extend([f32::NAN; 4]);
        assert!(approx(threshold_from(&few), NO_MATCH_BELOW));
    }
}
