//! Fuses the dense and full-text lists into one ranking, as the bake-off measured it: each list's scores
//! min-max normalised, then a weighted sum (`bakeoff/score.py`'s `convex`).

use std::cmp::Ordering;
use std::collections::HashMap;

use crate::store::StoredHit;

/// Chunks per list before fusion, and the span each list is normalised over.
pub const DEPTH: usize = 400;
/// The dense list's weight; the full-text list gets the rest. Untuned.
pub const DENSE_WEIGHT: f32 = 0.5;

/// Chunks of each list the reranker scores in deep search. The gain comes from lifting chunks low in the union
/// of the two, so fewer loses it (measured in the bake-off).
pub const RERANK_DEPTH: u32 = 20;
/// Deep search's weights, as `bakeoff/tune.py` fitted them on judged labels: the dense list's share of the two lists,
/// and the reranker's on top of them.
pub const DEEP_DENSE_WEIGHT: f32 = 0.6;
pub const RERANK_WEIGHT: f32 = 1.0;

type Key = (String, String, u32, u32);

/// A chunk after fusion: `hit.score` holds the fused score, and each rank says where the chunk stood in that list
/// (1 is first; None when the list did not have it). `similarity` keeps the dense list's own cosine similarity,
/// whose scale, unlike the fused score's, means the same from one query to the next.
#[derive(Debug, Clone, PartialEq)]
pub struct Fused {
    pub hit: StoredHit,
    pub dense_rank: Option<u32>,
    pub keyword_rank: Option<u32>,
    pub similarity: Option<f32>,
}

impl Fused {
    /// Whether deep search hands this chunk to the reranker.
    pub fn reranked(&self) -> bool {
        let within = |rank: Option<u32>| rank.is_some_and(|rank| rank <= RERANK_DEPTH);
        within(self.dense_rank) || within(self.keyword_rank)
    }
}

/// The `k` best chunks of `fused` once the reranker has spoken. `scores` holds its score for each chunk `reranked`
/// picks, in order. They are normalised to 0 to 1 on their own and added on top of the fused score at `RERANK_WEIGHT`;
/// a chunk it did not see adds nothing, and scores that are all equal add nothing.
pub fn add_reranker(mut fused: Vec<Fused>, scores: &[f32], k: usize) -> Vec<Fused> {
    let high = scores.iter().copied().fold(f32::NEG_INFINITY, f32::max);
    let low = scores.iter().copied().fold(f32::INFINITY, f32::min);
    let mut scores = scores.iter();
    for chunk in fused.iter_mut().filter(|chunk| chunk.reranked()) {
        if let Some(score) = scores.next()
            && high > low
        {
            chunk.hit.score += RERANK_WEIGHT * (score - low) / (high - low);
        }
    }
    sort(&mut fused);
    fused.truncate(k);
    fused
}

fn sort(ranked: &mut [Fused]) {
    ranked.sort_by(|a, b| match b.hit.score.total_cmp(&a.hit.score) {
        Ordering::Equal => key(&a.hit).cmp(&key(&b.hit)),
        order => order,
    });
}

fn key(hit: &StoredHit) -> Key {
    (hit.repo.clone(), hit.path.clone(), hit.start_line, hit.end_line)
}

/// The `k` best chunks by `dense_weight * dense + (1 - dense_weight) * full_text`, where `dense` holds cosine
/// similarities and `full_text` BM25 scores, each list at most `depth` long and normalised to 0 to 1 on its own.
///
/// A full-text list shorter than `depth` is normalised against 0, the score of a chunk with no query term, as the
/// bake-off's list over every chunk was; so a lone match gets the list's full weight. A list whose scores are all
/// equal adds nothing. Ties go to the earlier repo, path and line, so the order is stable.
pub fn fuse(dense: Vec<StoredHit>, full_text: Vec<StoredHit>, depth: usize, dense_weight: f32, k: usize) -> Vec<Fused> {
    let floor = (full_text.len() < depth).then_some(0.0);
    let mut fused: HashMap<Key, Fused> = HashMap::new();
    let lists = [
        (true, dense_weight, dense, None),
        (false, 1.0 - dense_weight, full_text, floor),
    ];
    for (is_dense, weight, hits, floor) in lists {
        let high = hits.iter().map(|h| h.score).fold(f32::NEG_INFINITY, f32::max);
        let low = floor.unwrap_or_else(|| hits.iter().map(|h| h.score).fold(f32::INFINITY, f32::min));
        // The lists come best first, so a hit's position is its rank.
        for (rank, hit) in (1..).zip(hits) {
            let share = if high > low {
                weight * (hit.score - low) / (high - low)
            } else {
                0.0
            };
            let raw = hit.score;
            let seen = fused.entry(key(&hit)).or_insert_with(|| Fused {
                hit: StoredHit { score: 0.0, ..hit },
                dense_rank: None,
                keyword_rank: None,
                similarity: None,
            });
            seen.hit.score += share;
            if is_dense {
                seen.dense_rank = Some(rank);
                seen.similarity = Some(raw);
            } else {
                seen.keyword_rank = Some(rank);
            }
        }
    }
    let mut ranked: Vec<Fused> = fused.into_values().collect();
    sort(&mut ranked);
    ranked.truncate(k);
    ranked
}

#[cfg(test)]
mod tests {
    use super::{Fused, RERANK_DEPTH, add_reranker, fuse};
    use crate::store::StoredHit;

    fn hit(path: &str, score: f32) -> StoredHit {
        StoredHit {
            repo: "github.com/a/one".to_owned(),
            path: path.to_owned(),
            start_line: 1,
            end_line: 60,
            commit: "c0ffee".to_owned(),
            blob_sha: "b10b".to_owned(),
            language: "Rust".to_owned(),
            licence_class: "P".to_owned(),
            licence_spdx: Some("MIT".to_owned()),
            licence_source: "config".to_owned(),
            text: String::new(),
            score,
        }
    }

    fn ranked(hits: &[Fused]) -> Vec<(&str, f32)> {
        hits.iter()
            .map(|f| (f.hit.path.as_str(), (f.hit.score * 1000.0).round() / 1000.0))
            .collect()
    }

    fn scored(path: &str, score: f32, dense_rank: Option<u32>, keyword_rank: Option<u32>) -> Fused {
        Fused {
            hit: hit(path, score),
            dense_rank,
            keyword_rank,
            similarity: None,
        }
    }

    #[test]
    fn the_reranker_sees_the_top_of_each_list() {
        assert!(scored("a.rs", 0.9, Some(RERANK_DEPTH), None).reranked());
        assert!(scored("b.rs", 0.9, Some(RERANK_DEPTH + 1), Some(1)).reranked());
        assert!(!scored("c.rs", 0.9, Some(RERANK_DEPTH + 1), Some(RERANK_DEPTH + 1)).reranked());
        assert!(!scored("d.rs", 0.9, None, None).reranked());
    }

    #[test]
    fn the_reranker_lifts_what_it_likes_on_top_of_the_fused_score() {
        let fused = vec![
            scored("a.rs", 0.9, Some(1), None),
            scored("b.rs", 0.6, Some(2), None),
            // The reranker never sees this one, so its score stands and the next score goes to c.rs.
            scored("skipped.rs", 0.7, Some(50), None),
            scored("c.rs", 0.2, None, Some(3)),
        ];
        let ranked = add_reranker(fused, &[0.1, 0.3, 0.9], 3);
        // Normalised over what it scored: a 0, b 0.25, c 1.
        assert_eq!(hits_of(&ranked), [("c.rs", 1.2), ("a.rs", 0.9), ("b.rs", 0.85)]);
    }

    #[test]
    fn a_reranker_with_one_opinion_changes_nothing() {
        let fused = vec![scored("a.rs", 0.9, Some(1), None), scored("b.rs", 0.6, Some(2), None)];
        assert_eq!(
            hits_of(&add_reranker(fused, &[0.4, 0.4], 2)),
            [("a.rs", 0.9), ("b.rs", 0.6)]
        );
    }

    fn hits_of(hits: &[Fused]) -> Vec<(&str, f32)> {
        ranked(hits)
    }

    #[test]
    fn each_hit_keeps_its_rank_in_both_lists() {
        let dense = vec![hit("a.rs", 0.9), hit("b.rs", 0.7), hit("c.rs", 0.5)];
        let full_text = vec![hit("c.rs", 12.0), hit("d.rs", 6.0)];
        let fused = fuse(dense, full_text, 3, 0.5, 4);
        let ranks: Vec<(&str, Option<u32>, Option<u32>)> = fused
            .iter()
            .map(|f| (f.hit.path.as_str(), f.dense_rank, f.keyword_rank))
            .collect();
        let similarities: Vec<Option<f32>> = fused.iter().map(|f| f.similarity).collect();
        assert_eq!(similarities, [Some(0.9), Some(0.5), Some(0.7), None]);
        assert_eq!(
            ranks,
            [
                ("a.rs", Some(1), None),
                ("c.rs", Some(3), Some(1)),
                ("b.rs", Some(2), None),
                ("d.rs", None, Some(2))
            ]
        );
    }

    #[test]
    fn each_list_is_normalised_and_weighted() {
        let dense = vec![hit("a.rs", 0.9), hit("b.rs", 0.7), hit("c.rs", 0.5)];
        let full_text = vec![hit("c.rs", 12.0), hit("d.rs", 6.0), hit("e.rs", 3.0)];
        let even = fuse(dense.clone(), full_text.clone(), 3, 0.5, 5);
        assert_eq!(
            ranked(&even),
            [
                ("a.rs", 0.5),
                ("c.rs", 0.5),
                ("b.rs", 0.25),
                ("d.rs", 0.167),
                ("e.rs", 0.0)
            ]
        );
        let leaning = fuse(dense, full_text, 3, 0.6, 2);
        assert_eq!(ranked(&leaning), [("a.rs", 0.6), ("c.rs", 0.4)]);
    }

    #[test]
    fn a_short_full_text_list_is_normalised_against_zero() {
        let dense = vec![hit("a.rs", 0.9), hit("b.rs", 0.8)];
        let full_text = vec![hit("b.rs", 4.0)];
        // b.rs is the dense list's minimum, so its 0.5 is all from the lone full-text match.
        assert_eq!(
            ranked(&fuse(dense, full_text, 2, 0.5, 2)),
            [("a.rs", 0.5), ("b.rs", 0.5)]
        );
    }

    #[test]
    fn a_list_of_equal_scores_adds_nothing() {
        let dense = vec![hit("a.rs", 0.4), hit("b.rs", 0.4)];
        let full_text = vec![hit("b.rs", 2.0), hit("c.rs", 1.0)];
        assert_eq!(
            ranked(&fuse(dense, full_text, 2, 0.5, 3)),
            [("b.rs", 0.5), ("a.rs", 0.0), ("c.rs", 0.0)]
        );
    }

    #[test]
    fn empty_lists_fuse_to_nothing_and_k_bounds_the_rest() {
        assert!(fuse(Vec::new(), Vec::new(), 100, 0.5, 5).is_empty());
        let dense = vec![hit("a.rs", 0.9), hit("b.rs", 0.1)];
        assert_eq!(ranked(&fuse(dense, Vec::new(), 100, 0.5, 1)), [("a.rs", 0.5)]);
    }
}
