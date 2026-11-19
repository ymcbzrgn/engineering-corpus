//! Grouping repos by approach for `corpus_compare` and `corpus_explore`:
//! average-linkage clustering on a blended distance needs no cluster count and drops no repo, and class-based TF-IDF
//! names what tells each group apart. `approaches` then lets MMR pick the five groups that differ most; `explore` keeps
//! every group that at least two independent repos back. The weights are starting points until the eval stratum can
//! tune them, so each can be set per call.

use std::collections::{BTreeMap, BTreeSet};
use std::fmt;

use crate::terms::terms;

/// The share of the distance that comes from the packages two repos import, when either imports any.
const PACKAGE_WEIGHT: f32 = 0.4;
/// Groups closer than this merge.
const CUT: f32 = 0.4;
/// MMR's balance between a group's relevance and its distance from the groups already picked.
const LAMBDA: f32 = 0.5;
pub const MAX_APPROACHES: usize = 5;
/// The fewest independent repos that make a group an option of `explore`.
pub const MIN_BACKING: usize = 2;
/// Terms and packages named per group.
const DISTINCTIVE: usize = 8;
/// Words that describe no approach: prose and keywords, whose counts would otherwise crowd the list. Shorter words go too.
const NOISE: &[&str] = &[
    "and", "are", "but", "can", "class", "const", "def", "else", "false", "for", "from", "function", "has", "have",
    "import", "let", "none", "not", "null", "pub", "public", "return", "self", "that", "the", "this", "true", "use",
    "var", "was", "will", "with", "you", "your",
];
const MIN_TERM_CHARS: usize = 3;

/// The settings of the grouping; each default is the starting point above.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Grouping {
    /// Groups closer than this merge.
    pub cut: f32,
    /// The share of the distance that comes from the packages two repos import, when either imports any.
    pub package_weight: f32,
    /// MMR's balance between a group's relevance and its distance from the groups already picked.
    pub lambda: f32,
}

impl Default for Grouping {
    fn default() -> Self {
        Self {
            cut: CUT,
            package_weight: PACKAGE_WEIGHT,
            lambda: LAMBDA,
        }
    }
}

impl Grouping {
    /// Each setting must be a number from 0 to 1: a weight, a share or a distance on the unit scale.
    pub fn validate(&self) -> Result<(), CompareError> {
        for (name, value) in [
            ("cut", self.cut),
            ("package_weight", self.package_weight),
            ("lambda", self.lambda),
        ] {
            if !(0.0..=1.0).contains(&value) {
                return Err(CompareError::Setting(name));
            }
        }
        Ok(())
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CompareError {
    /// A setting that is not a number from 0 to 1 (`min_backing`: not at least 1).
    Setting(&'static str),
    /// `explore` needs one lineage for each profile.
    Lineages { profiles: usize, lineages: usize },
}

impl fmt::Display for CompareError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Setting("min_backing") => f.write_str("min_backing must be at least 1"),
            Self::Setting(name) => write!(f, "{name} must be a number from 0 to 1"),
            Self::Lineages { profiles, lineages } => {
                write!(f, "{lineages} lineages for {profiles} profiles: give one for each")
            }
        }
    }
}

impl std::error::Error for CompareError {}

/// What one repo brings to a problem.
#[derive(Debug, Clone, Default)]
pub struct RepoProfile {
    /// Its best chunk's fused score.
    pub relevance: f32,
    /// The vectors of its best chunks.
    pub vectors: Vec<Vec<f32>>,
    /// The packages their files import.
    pub packages: BTreeSet<String>,
    /// Their texts, for the terms that tell groups apart.
    pub texts: Vec<String>,
}

/// One group of repos, by index into the profiles, best member first.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Approach {
    pub members: Vec<usize>,
    /// The terms and packages this group has and the others lack, most telling first.
    pub terms: Vec<String>,
    pub packages: Vec<String>,
}

/// Repos grouped by what they do: the groups by index into the profiles, each with its best member first, and the
/// centroid of every repo.
struct Clustered {
    centroids: Vec<Vec<f32>>,
    groups: Vec<Vec<usize>>,
}

fn cluster(profiles: &[RepoProfile], grouping: &Grouping) -> Clustered {
    let centroids: Vec<Vec<f32>> = profiles.iter().map(|profile| centroid(&profile.vectors)).collect();
    let distances: Vec<Vec<f32>> = (0..profiles.len())
        .map(|a| {
            (0..profiles.len())
                .map(|b| {
                    distance(
                        &centroids[a],
                        &centroids[b],
                        &profiles[a].packages,
                        &profiles[b].packages,
                        grouping.package_weight,
                    )
                })
                .collect()
        })
        .collect();
    let by_relevance = |a: &usize, b: &usize| profiles[*b].relevance.total_cmp(&profiles[*a].relevance).then(a.cmp(b));
    let mut groups = average_linkage(&distances, grouping.cut);
    for group in &mut groups {
        group.sort_by(by_relevance);
    }
    Clustered { centroids, groups }
}

/// What tells each group apart, over all of them: its terms, then its packages, most telling first.
fn tell_apart(profiles: &[RepoProfile], groups: &[Vec<usize>]) -> Vec<(Vec<String>, Vec<String>)> {
    let term_counts: Vec<BTreeMap<String, f32>> = groups.iter().map(|group| group_terms(profiles, group)).collect();
    let package_counts: Vec<BTreeMap<String, f32>> =
        groups.iter().map(|group| group_packages(profiles, group)).collect();
    distinctive(&term_counts)
        .into_iter()
        .zip(distinctive(&package_counts))
        .collect()
}

/// Up to [`MAX_APPROACHES`] groups that differ, the most relevant first.
pub fn approaches(profiles: &[RepoProfile], grouping: &Grouping) -> Vec<Approach> {
    let Clustered { centroids, groups } = cluster(profiles, grouping);
    let group_centroids: Vec<Vec<f32>> = groups
        .iter()
        .map(|group| centroid(&group.iter().map(|&m| centroids[m].clone()).collect::<Vec<_>>()))
        .collect();
    let relevance: Vec<f32> = groups.iter().map(|group| profiles[group[0]].relevance).collect();
    // MMR decides which groups make it; the most relevant comes first among them.
    let mut picked = pick(&relevance, &group_centroids, MAX_APPROACHES, grouping.lambda);
    picked.sort_by(|a, b| relevance[*b].total_cmp(&relevance[*a]).then(a.cmp(b)));
    let apart = tell_apart(profiles, &groups);
    picked
        .into_iter()
        .map(|at| Approach {
            members: groups[at].clone(),
            terms: apart[at].0.clone(),
            packages: apart[at].1.clone(),
        })
        .collect()
}

/// The design space of a question: every group that at least `min_backing` independent repos back, and the repos left
/// over.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Explored {
    /// Best backed first, then most relevant; none is dropped for looking like another.
    pub options: Vec<Approach>,
    /// The members of the groups too thinly backed to be options, most relevant group first.
    pub leads: Vec<Vec<usize>>,
}

/// Groups the repos like [`approaches`] but keeps them all: a group is an option when its repos have `min_backing` or
/// more distinct lineages (`lineages[i]` is what makes profile `i` one backer: an owner, or for a fork the owner of the
/// repo it was forked from), and its members are leads otherwise.
pub fn explore(
    profiles: &[RepoProfile],
    lineages: &[String],
    grouping: &Grouping,
    min_backing: usize,
) -> Result<Explored, CompareError> {
    grouping.validate()?;
    if min_backing == 0 {
        return Err(CompareError::Setting("min_backing"));
    }
    if profiles.len() != lineages.len() {
        return Err(CompareError::Lineages {
            profiles: profiles.len(),
            lineages: lineages.len(),
        });
    }
    let groups = cluster(profiles, grouping).groups;
    let apart = tell_apart(profiles, &groups);
    let backing = |group: &[usize]| {
        group
            .iter()
            .map(|&member| lineages[member].as_str())
            .collect::<BTreeSet<_>>()
            .len()
    };
    // The most relevant group first (a group's relevance is its best member's), then, among the options, the best
    // backed: a stable sort keeps the relevance order inside equal backing.
    let mut order: Vec<usize> = (0..groups.len()).collect();
    order.sort_by(|&a, &b| {
        profiles[groups[b][0]]
            .relevance
            .total_cmp(&profiles[groups[a][0]].relevance)
            .then(a.cmp(&b))
    });
    let (mut options, leads): (Vec<usize>, Vec<usize>) =
        order.into_iter().partition(|&at| backing(&groups[at]) >= min_backing);
    options.sort_by_key(|&at| std::cmp::Reverse(backing(&groups[at])));
    Ok(Explored {
        options: options
            .into_iter()
            .map(|at| Approach {
                members: groups[at].clone(),
                terms: apart[at].0.clone(),
                packages: apart[at].1.clone(),
            })
            .collect(),
        leads: leads.into_iter().map(|at| groups[at].clone()).collect(),
    })
}

/// The normalised mean of `vectors`; empty for none.
fn centroid(vectors: &[Vec<f32>]) -> Vec<f32> {
    let Some(first) = vectors.first() else {
        return Vec::new();
    };
    let mut sum = vec![0.0; first.len()];
    for vector in vectors {
        for (total, value) in sum.iter_mut().zip(vector) {
            *total += value;
        }
    }
    let norm = sum.iter().map(|x| x * x).sum::<f32>().sqrt();
    if norm > 0.0 {
        sum.iter_mut().for_each(|x| *x /= norm);
    }
    sum
}

/// Cosine of two normalised vectors; 0 when either is empty.
fn cosine(a: &[f32], b: &[f32]) -> f32 {
    a.iter().zip(b).map(|(x, y)| x * y).sum()
}

/// The blended distance, 0 to 1: cosine between centroids, and Jaccard between package sets when either has any.
fn distance(
    a: &[f32],
    b: &[f32],
    packages_a: &BTreeSet<String>,
    packages_b: &BTreeSet<String>,
    package_weight: f32,
) -> f32 {
    let cosine_distance = (1.0 - cosine(a, b)).clamp(0.0, 1.0);
    let union = packages_a.union(packages_b).count();
    if union == 0 {
        return cosine_distance;
    }
    let jaccard = packages_a.intersection(packages_b).count() as f32 / union as f32;
    (1.0 - package_weight) * cosine_distance + package_weight * (1.0 - jaccard)
}

/// Agglomerative clustering: the two groups with the lowest mean pairwise distance merge until none is below `cut`.
fn average_linkage(distances: &[Vec<f32>], cut: f32) -> Vec<Vec<usize>> {
    let mut groups: Vec<Vec<usize>> = (0..distances.len()).map(|at| vec![at]).collect();
    loop {
        let mut closest: Option<(f32, usize, usize)> = None;
        for a in 0..groups.len() {
            for b in a + 1..groups.len() {
                let pairs = groups[a].iter().flat_map(|&x| groups[b].iter().map(move |&y| (x, y)));
                let sum: f32 = pairs.map(|(x, y)| distances[x][y]).sum();
                let mean = sum / (groups[a].len() * groups[b].len()) as f32;
                if mean < cut && closest.is_none_or(|(best, ..)| mean < best) {
                    closest = Some((mean, a, b));
                }
            }
        }
        let Some((_, a, b)) = closest else {
            return groups;
        };
        let merged = groups.remove(b);
        groups[a].extend(merged);
    }
}

/// Maximal marginal relevance: each next pick weighs its relevance against its closeness to those already picked.
fn pick(relevance: &[f32], centroids: &[Vec<f32>], limit: usize, lambda: f32) -> Vec<usize> {
    let mut picked: Vec<usize> = Vec::new();
    let mut left: Vec<usize> = (0..relevance.len()).collect();
    while picked.len() < limit && !left.is_empty() {
        let value = |candidate: usize| {
            let closest = picked
                .iter()
                .map(|&other| cosine(&centroids[candidate], &centroids[other]))
                .fold(f32::NEG_INFINITY, f32::max)
                .max(0.0);
            lambda * relevance[candidate] - (1.0 - lambda) * closest
        };
        let mut best = 0;
        for position in 1..left.len() {
            if value(left[position]) > value(left[best]) {
                best = position;
            }
        }
        picked.push(left.remove(best));
    }
    picked
}

fn group_terms(profiles: &[RepoProfile], group: &[usize]) -> BTreeMap<String, f32> {
    let mut counts = BTreeMap::new();
    for text in group.iter().flat_map(|&member| &profiles[member].texts) {
        for term in terms(text) {
            if term.chars().count() >= MIN_TERM_CHARS && !NOISE.contains(&term.as_str()) {
                *counts.entry(term).or_insert(0.0) += 1.0;
            }
        }
    }
    counts
}

fn group_packages(profiles: &[RepoProfile], group: &[usize]) -> BTreeMap<String, f32> {
    let mut counts = BTreeMap::new();
    for package in group.iter().flat_map(|&member| &profiles[member].packages) {
        *counts.entry(package.clone()).or_insert(0.0) += 1.0;
    }
    counts
}

/// Class-based TF-IDF (BERTopic's): a term's share of its group, times `log(1 + A / f)`, with `A` the mean words per
/// group and `f` the term's count over all groups. A term every group shares says nothing, so it is left out.
fn distinctive(groups: &[BTreeMap<String, f32>]) -> Vec<Vec<String>> {
    let mut overall: BTreeMap<&str, (f32, usize)> = BTreeMap::new();
    for group in groups {
        for (term, count) in group {
            let seen = overall.entry(term).or_insert((0.0, 0));
            seen.0 += count;
            seen.1 += 1;
        }
    }
    let totals: Vec<f32> = groups.iter().map(|group| group.values().sum()).collect();
    let average = totals.iter().sum::<f32>() / groups.len().max(1) as f32;
    groups
        .iter()
        .zip(&totals)
        .map(|(group, total)| {
            let mut scored: Vec<(f32, &String)> = group
                .iter()
                .filter(|(term, _)| groups.len() < 2 || overall[term.as_str()].1 < groups.len())
                .map(|(term, count)| {
                    let share = count / total;
                    (share * (1.0 + average / overall[term.as_str()].0).ln(), term)
                })
                .collect();
            scored.sort_by(|a, b| b.0.total_cmp(&a.0).then(a.1.cmp(b.1)));
            scored
                .into_iter()
                .take(DISTINCTIVE)
                .map(|(_, term)| term.clone())
                .collect()
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The grouping with its default settings, which is what most of these tests are about.
    fn approaches(profiles: &[RepoProfile]) -> Vec<Approach> {
        super::approaches(profiles, &Grouping::default())
    }

    fn unit(values: &[f32]) -> Vec<f32> {
        let norm = values.iter().map(|x| x * x).sum::<f32>().sqrt();
        values.iter().map(|x| x / norm).collect()
    }

    fn profile(relevance: f32, vector: &[f32], packages: &[&str], text: &str) -> RepoProfile {
        RepoProfile {
            relevance,
            vectors: vec![unit(vector)],
            packages: packages.iter().map(|p| (*p).to_owned()).collect(),
            texts: vec![text.to_owned()],
        }
    }

    #[test]
    fn repos_that_look_alike_form_one_group_best_member_first() {
        let found = approaches(&[
            profile(0.7, &[1.0, 0.0, 0.0], &[], "queue worker"),
            profile(0.9, &[1.0, 0.1, 0.0], &[], "queue broker"),
            profile(0.8, &[0.0, 1.0, 0.0], &[], "cron schedule"),
        ]);
        let members: Vec<&[usize]> = found.iter().map(|group| group.members.as_slice()).collect();
        assert_eq!(members, [&[1, 0][..], &[2][..]]);
    }

    #[test]
    fn shared_packages_pull_repos_together_and_different_ones_push_them_apart() {
        let close = unit(&[1.0, 0.2]);
        let packages = |names: &[&str]| names.iter().map(|n| (*n).to_owned()).collect::<BTreeSet<_>>();
        let same = distance(
            &close,
            &[1.0, 0.0],
            &packages(&["redis"]),
            &packages(&["redis"]),
            PACKAGE_WEIGHT,
        );
        let apart = distance(
            &close,
            &[1.0, 0.0],
            &packages(&["redis"]),
            &packages(&["kafka"]),
            PACKAGE_WEIGHT,
        );
        let neither = distance(&close, &[1.0, 0.0], &packages(&[]), &packages(&[]), PACKAGE_WEIGHT);
        assert!(same < neither, "{same} {neither}");
        assert!(apart > CUT, "{apart}");
        assert!(same < CUT, "{same}");
        // No packages on either side: the cosine alone, not a free 0.4 for two empty sets.
        assert!(
            (neither - (1.0 - cosine(&close, &[1.0, 0.0]))).abs() < 1e-6,
            "{neither}"
        );
    }

    #[test]
    fn average_linkage_merges_by_the_mean_and_stops_at_the_cut() {
        // 0 and 1 are close; 2 is close to 1 alone, so its mean distance to the pair stays above the cut.
        let distances = vec![vec![0.0, 0.1, 0.9], vec![0.1, 0.0, 0.3], vec![0.9, 0.3, 0.0]];
        assert_eq!(average_linkage(&distances, 0.4), [vec![0, 1], vec![2]]);
        assert_eq!(average_linkage(&distances, 0.7), [vec![0, 1, 2]]);
        assert_eq!(average_linkage(&distances, 0.05), [vec![0], vec![1], vec![2]]);
        assert!(average_linkage(&[], 0.4).is_empty());
    }

    #[test]
    fn mmr_skips_a_near_copy_of_what_it_already_picked() {
        let centroids = vec![unit(&[1.0, 0.0]), unit(&[1.0, 0.01]), unit(&[0.0, 1.0])];
        // The second is more relevant than the third, but says the same as the first.
        assert_eq!(pick(&[1.0, 0.9, 0.5], &centroids, 2, LAMBDA), [0, 2]);
        assert_eq!(pick(&[1.0, 0.9, 0.5], &centroids, 9, LAMBDA), [0, 2, 1]);
        assert_eq!(pick(&[1.0, 0.9, 0.5], &centroids, 1, LAMBDA), [0]);
        assert!(pick(&[], &[], 3, LAMBDA).is_empty());
    }

    #[test]
    fn groups_come_back_by_relevance_whatever_order_mmr_picked_them_in() {
        let found = approaches(&[
            profile(0.9, &[1.0, 0.0], &["a"], "x"),
            profile(0.8, &[1.0, 0.3], &["b"], "x"),
            profile(0.5, &[0.0, 1.0], &["c"], "x"),
        ]);
        let members: Vec<&[usize]> = found.iter().map(|group| group.members.as_slice()).collect();
        assert_eq!(members, [&[0][..], &[1][..], &[2][..]]);
    }

    #[test]
    fn at_most_five_groups_come_back_and_none_is_empty() {
        let profiles: Vec<RepoProfile> = (0..8)
            .map(|at| {
                let mut vector = vec![0.0; 8];
                vector[at] = 1.0;
                profile(1.0 - at as f32 / 10.0, &vector, &[], "x")
            })
            .collect();
        let found = approaches(&profiles);
        assert_eq!(found.len(), MAX_APPROACHES);
        assert_eq!(found[0].members, [0]);
        assert!(found.iter().all(|group| !group.members.is_empty()));
    }

    #[test]
    fn what_tells_a_group_apart_is_what_the_others_lack() {
        let found = approaches(&[
            profile(0.9, &[1.0, 0.0], &["redis"], "enqueue enqueue shared"),
            profile(0.8, &[0.0, 1.0], &["apscheduler"], "cron cron shared"),
        ]);
        assert_eq!(found[0].terms, ["enqueue"]);
        assert_eq!(found[1].terms, ["cron"]);
        assert_eq!(found[0].packages, ["redis"]);
        assert_eq!(found[1].packages, ["apscheduler"]);
    }

    #[test]
    fn a_rare_term_outranks_a_common_one_and_the_list_stays_short() {
        let counts = |pairs: &[(&str, f32)]| {
            pairs
                .iter()
                .map(|(term, count)| ((*term).to_owned(), *count))
                .collect::<BTreeMap<_, _>>()
        };
        let found = distinctive(&[
            counts(&[("zeta", 2.0), ("alpha", 2.0)]),
            counts(&[("alpha", 5.0), ("beta", 1.0)]),
            counts(&[("gamma", 1.0)]),
        ]);
        assert_eq!(found[0], ["zeta", "alpha"]);
        let many: Vec<(String, f32)> = (0..DISTINCTIVE + 3).map(|n| (format!("t{n}"), 1.0)).collect();
        let named: Vec<(&str, f32)> = many.iter().map(|(term, count)| (term.as_str(), *count)).collect();
        assert_eq!(distinctive(&[counts(&named)])[0].len(), DISTINCTIVE);
    }

    #[test]
    fn a_centroid_is_the_normalised_mean() {
        let middle = centroid(&[vec![1.0, 0.0], vec![0.0, 1.0]]);
        assert!((middle[0] - std::f32::consts::FRAC_1_SQRT_2).abs() < 1e-6, "{middle:?}");
        assert_eq!(centroid(&[vec![0.0, 0.0]]), [0.0, 0.0]);
        assert!(centroid(&[]).is_empty());
    }

    #[test]
    fn prose_keywords_and_short_words_describe_no_approach() {
        let found = approaches(&[profile(0.9, &[1.0, 0.0], &[], "self.retry = the backoff() if x to y")]);
        assert_eq!(found[0].terms, ["backoff", "retry"]);
    }

    #[test]
    fn a_single_group_still_names_its_terms() {
        let found = approaches(&[profile(0.9, &[1.0, 0.0], &["redis"], "enqueue")]);
        assert_eq!(found[0].terms, ["enqueue"]);
        assert_eq!(found[0].packages, ["redis"]);
    }

    #[test]
    fn a_repo_without_vectors_and_no_repos_at_all_are_handled() {
        let empty = RepoProfile {
            relevance: 0.5,
            ..RepoProfile::default()
        };
        assert_eq!(approaches(&[empty]).len(), 1);
        assert!(approaches(&[]).is_empty());
    }

    #[test]
    fn the_same_input_gives_the_same_groups() {
        let profiles = [profile(0.5, &[1.0, 0.0], &[], "a"), profile(0.5, &[0.0, 1.0], &[], "b")];
        assert_eq!(approaches(&profiles), approaches(&profiles));
        assert_eq!(approaches(&profiles)[0].members, [0]);
    }

    fn owners(names: &[&str]) -> Vec<String> {
        names.iter().map(|name| (*name).to_owned()).collect()
    }

    fn explored(profiles: &[RepoProfile], lineages: &[&str]) -> Explored {
        explore(profiles, &owners(lineages), &Grouping::default(), MIN_BACKING).expect("explored")
    }

    fn members(groups: &[Approach]) -> Vec<&[usize]> {
        groups.iter().map(|group| group.members.as_slice()).collect()
    }

    #[test]
    fn a_group_of_two_owners_is_an_option_and_one_owner_twice_is_a_lead() {
        let found = explored(
            &[
                profile(0.9, &[1.0, 0.0, 0.0], &[], "queue worker"),
                profile(0.8, &[1.0, 0.1, 0.0], &[], "queue broker"),
                profile(0.7, &[0.0, 1.0, 0.0], &[], "cron schedule"),
                profile(0.6, &[0.0, 1.0, 0.1], &[], "cron timer"),
            ],
            &["alice", "bob", "carol", "carol"],
        );
        assert_eq!(members(&found.options), [&[0, 1][..]]);
        assert_eq!(found.leads, [vec![2, 3]]);
    }

    #[test]
    fn a_fork_and_its_parent_are_one_backer() {
        // The caller gives a fork the lineage of the repo it was forked from, so these two are one backer.
        let found = explored(
            &[
                profile(0.9, &[1.0, 0.0], &[], "queue"),
                profile(0.8, &[1.0, 0.05], &[], "queue"),
            ],
            &["upstream", "upstream"],
        );
        assert!(found.options.is_empty());
        assert_eq!(found.leads, [vec![0, 1]]);
    }

    #[test]
    fn options_come_best_backed_first_then_by_relevance() {
        let found = explored(
            &[
                profile(0.9, &[1.0, 0.0, 0.0], &[], "alpha"),
                profile(0.85, &[1.0, 0.1, 0.0], &[], "alpha"),
                profile(0.7, &[0.0, 1.0, 0.0], &[], "beta"),
                profile(0.69, &[0.0, 1.0, 0.1], &[], "beta"),
                profile(0.68, &[0.0, 1.0, 0.0], &[], "beta"),
                profile(0.8, &[0.0, 0.0, 1.0], &[], "gamma"),
                profile(0.79, &[0.0, 0.1, 1.0], &[], "gamma"),
            ],
            &["a", "b", "c", "d", "e", "f", "g"],
        );
        // Three backers beat two; of the two-backer groups the more relevant one comes first.
        assert_eq!(members(&found.options), [&[2, 3, 4][..], &[0, 1][..], &[5, 6][..]]);
        assert!(found.leads.is_empty());
    }

    #[test]
    fn no_option_is_dropped_for_looking_like_another_and_there_is_no_cap() {
        let profiles: Vec<RepoProfile> = (0..8)
            .flat_map(|at| {
                let mut vector = vec![0.0; 8];
                vector[at] = 1.0;
                let mut near = vector.clone();
                near[(at + 1) % 8] = 0.05;
                [
                    profile(1.0 - at as f32 / 20.0, &vector, &[], "x"),
                    profile(0.9 - at as f32 / 20.0, &near, &[], "x"),
                ]
            })
            .collect();
        let names: Vec<String> = (0..16).map(|n| format!("owner{n}")).collect();
        let found = explore(&profiles, &names, &Grouping::default(), MIN_BACKING).expect("explored");
        assert_eq!(found.options.len(), 8);
        assert!(found.options.len() > MAX_APPROACHES);
        assert!(found.leads.is_empty());
    }

    #[test]
    fn min_backing_sets_how_many_owners_make_an_option() {
        let profiles = [
            profile(0.9, &[1.0, 0.0], &[], "queue"),
            profile(0.8, &[1.0, 0.05], &[], "queue"),
        ];
        let lineages = owners(&["a", "b"]);
        let three = explore(&profiles, &lineages, &Grouping::default(), 3).expect("explored");
        assert!(three.options.is_empty());
        assert_eq!(three.leads, [vec![0, 1]]);
        let one = explore(&profiles, &owners(&["a", "a"]), &Grouping::default(), 1).expect("explored");
        assert_eq!(members(&one.options), [&[0, 1][..]]);
    }

    #[test]
    fn leads_come_most_relevant_group_first() {
        let found = explored(
            &[
                profile(0.4, &[1.0, 0.0, 0.0], &[], "a"),
                profile(0.9, &[0.0, 1.0, 0.0], &[], "b"),
                profile(0.6, &[0.0, 0.0, 1.0], &[], "c"),
            ],
            &["x", "y", "z"],
        );
        assert!(found.options.is_empty());
        assert_eq!(found.leads, [vec![1], vec![2], vec![0]]);
    }

    #[test]
    fn what_tells_an_option_apart_is_measured_against_every_group_the_leads_too() {
        let found = explored(
            &[
                profile(0.9, &[1.0, 0.0], &["redis"], "enqueue shared"),
                profile(0.8, &[1.0, 0.1], &["redis"], "enqueue shared"),
                profile(0.5, &[0.0, 1.0], &["redis"], "shared lonely"),
            ],
            &["a", "b", "c"],
        );
        assert_eq!(members(&found.options), [&[0, 1][..]]);
        assert_eq!(found.leads, [vec![2]]);
        // `shared` is in the lead as well, so it says nothing about the option; `redis` is in both groups too.
        assert_eq!(found.options[0].terms, ["enqueue"]);
        assert!(found.options[0].packages.is_empty());
    }

    #[test]
    fn the_settings_change_the_groups() {
        let profiles = [
            profile(0.9, &[1.0, 0.0], &["redis"], "queue"),
            profile(0.8, &[1.0, 0.0], &["kafka"], "queue"),
        ];
        let lineages = owners(&["a", "b"]);
        // Different packages push identical vectors apart (distance 0.4, not below the cut) ...
        let apart = explore(&profiles, &lineages, &Grouping::default(), MIN_BACKING).expect("explored");
        assert!(apart.options.is_empty());
        // ... unless packages count for nothing, or the cut is looser.
        for grouping in [
            Grouping {
                package_weight: 0.0,
                ..Grouping::default()
            },
            Grouping {
                cut: 0.5,
                ..Grouping::default()
            },
        ] {
            let merged = explore(&profiles, &lineages, &grouping, MIN_BACKING).expect("explored");
            assert_eq!(members(&merged.options), [&[0, 1][..]], "{grouping:?}");
        }
        // A cut of 0 merges nothing: every repo is its own group, backed once.
        let none = Grouping {
            cut: 0.0,
            ..Grouping::default()
        };
        let singles = explore(&profiles, &lineages, &none, MIN_BACKING).expect("explored");
        assert!(singles.options.is_empty());
        assert_eq!(singles.leads, [vec![0], vec![1]]);
        // approaches() takes the same settings.
        assert_eq!(super::approaches(&profiles, &none).len(), 2);
        let loose = Grouping {
            cut: 0.5,
            ..Grouping::default()
        };
        assert_eq!(super::approaches(&profiles, &loose).len(), 1);
    }

    #[test]
    fn lambda_sets_how_much_a_near_copy_costs_in_approaches() {
        // Five groups on their own axes, and a sixth that is a near-copy of the first with another package.
        let axis = |at: usize| {
            let mut vector = vec![0.0; 6];
            vector[at] = 1.0;
            vector
        };
        let mut copy = axis(0);
        copy[5] = 0.3;
        let profiles = [
            profile(1.0, &axis(0), &["p0"], "x"),
            profile(0.95, &axis(1), &["p1"], "x"),
            profile(0.9, &axis(2), &["p2"], "x"),
            profile(0.85, &axis(3), &["p3"], "x"),
            profile(0.8, &axis(4), &["p4"], "x"),
            profile(0.91, &copy, &["p5"], "x"),
        ];
        // The default weighs diversity: of six groups only five fit, and the near-copy is the one left out.
        let found = super::approaches(&profiles, &Grouping::default());
        assert_eq!(members(&found), [&[0][..], &[1][..], &[2][..], &[3][..], &[4][..]]);
        // Relevance alone keeps the near-copy and drops the least relevant group.
        let by_relevance = Grouping {
            lambda: 1.0,
            ..Grouping::default()
        };
        let found = super::approaches(&profiles, &by_relevance);
        assert_eq!(members(&found), [&[0][..], &[1][..], &[5][..], &[2][..], &[3][..]]);
    }

    #[test]
    fn nothing_in_nothing_out_and_the_same_input_gives_the_same_map() {
        let none = explore(&[], &[], &Grouping::default(), MIN_BACKING).expect("explored");
        assert!(none.options.is_empty() && none.leads.is_empty());
        let profiles = [profile(0.5, &[1.0, 0.0], &[], "a"), profile(0.5, &[0.0, 1.0], &[], "b")];
        let lineages = owners(&["x", "y"]);
        let first = explore(&profiles, &lineages, &Grouping::default(), MIN_BACKING).expect("explored");
        let again = explore(&profiles, &lineages, &Grouping::default(), MIN_BACKING).expect("explored");
        assert_eq!(first, again);
    }

    #[test]
    fn a_repo_without_vectors_is_still_placed() {
        let empty = RepoProfile {
            relevance: 0.5,
            ..RepoProfile::default()
        };
        let found = explore(&[empty], &owners(&["x"]), &Grouping::default(), MIN_BACKING).expect("explored");
        assert!(found.options.is_empty());
        assert_eq!(found.leads, [vec![0]]);
    }

    #[test]
    fn bad_settings_and_unequal_lengths_are_errors_that_name_the_fault() {
        let profiles = [profile(0.5, &[1.0, 0.0], &[], "a")];
        let one = owners(&["x"]);
        assert_eq!(
            explore(&profiles, &[], &Grouping::default(), MIN_BACKING),
            Err(CompareError::Lineages {
                profiles: 1,
                lineages: 0
            })
        );
        assert_eq!(
            explore(&profiles, &one, &Grouping::default(), 0),
            Err(CompareError::Setting("min_backing"))
        );
        for (grouping, name) in [
            (
                Grouping {
                    cut: 1.5,
                    ..Grouping::default()
                },
                "cut",
            ),
            (
                Grouping {
                    package_weight: -0.1,
                    ..Grouping::default()
                },
                "package_weight",
            ),
            (
                Grouping {
                    lambda: f32::NAN,
                    ..Grouping::default()
                },
                "lambda",
            ),
        ] {
            assert_eq!(
                explore(&profiles, &one, &grouping, MIN_BACKING),
                Err(CompareError::Setting(name))
            );
            assert_eq!(grouping.validate(), Err(CompareError::Setting(name)));
        }
        assert!(
            CompareError::Setting("cut")
                .to_string()
                .contains("cut must be a number from 0 to 1")
        );
        assert!(
            CompareError::Lineages {
                profiles: 3,
                lineages: 2
            }
            .to_string()
            .contains("2 lineages for 3 profiles")
        );
    }
}
