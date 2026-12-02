//! Cross-encoder reranking on the CPU with ONNX Runtime, for the opt-in deep search: the official int8 export
//! of gte-reranker-modernbert-base (Apache-2.0), scored the way the bake-off measured it (`bakeoff/rerank.py --onnx`):
//! query and chunk as a pair, at most 512 tokens, a sigmoid over the single logit. Pairs run one at a time, with no
//! padding: padding moves an int8 score by up to 0.03, and over the CI gate one at a time gave nDCG@10 0.960 against
//! 0.955 for batches of 16, at the same speed and 1.4 GB against 3.3 GB.

use std::path::{Path, PathBuf};

use ort::session::Session;
use ort::value::Tensor;
use tokenizers::{Tokenizer, TruncationParams};

use crate::embed::{EmbedError, cpu_session, runtime};

/// Query and chunk together. The gain was measured at this length; a longer one costs seconds and adds little.
pub const MAX_PAIR_TOKENS: usize = 512;
const MODEL_REPO: &str = "Alibaba-NLP/gte-reranker-modernbert-base";
const MODEL_REVISION: &str = "f7481e6055501a30fb19d090657df9ec1f79ab2c";
const MODEL_FILE: &str = "onnx/model_int8.onnx";
/// The graph's only output: one logit per pair.
const OUTPUT: &str = "logits";

/// What deep search needs from a reranker. Tests use a small deterministic fake.
pub trait TextReranker {
    /// A score from 0 to 1 for each text against `query`, in input order.
    fn score(&mut self, query: &str, texts: &[String]) -> Result<Vec<f32>, EmbedError>;
}

pub struct Reranker {
    session: Session,
    tokenizer: Tokenizer,
}

impl Reranker {
    /// Loads gte-reranker-modernbert-base, downloading it into `cache_dir` on first use (about 150 MB).
    pub fn gte(cache_dir: PathBuf) -> Result<Self, EmbedError> {
        let repo = hf_hub::api::sync::ApiBuilder::from_cache(hf_hub::Cache::new(cache_dir))
            .build()
            .map_err(|err| EmbedError::Download(err.to_string()))?
            .repo(hf_hub::Repo::with_revision(
                MODEL_REPO.to_owned(),
                hf_hub::RepoType::Model,
                MODEL_REVISION.to_owned(),
            ));
        let fetch = |file: &str| {
            repo.get(file)
                .map_err(|err| EmbedError::Download(format!("{file}: {err}")))
        };
        Self::from_files(&fetch(MODEL_FILE)?, &fetch("tokenizer.json")?)
    }

    pub fn gte_local(directory: &Path) -> Result<Self, EmbedError> {
        use crate::embed::local_model_file;

        Self::from_files(
            &local_model_file(directory, MODEL_FILE)?,
            &local_model_file(directory, "tokenizer.json")?,
        )
    }

    fn from_files(model_file: &Path, tokenizer_file: &Path) -> Result<Self, EmbedError> {
        let mut tokenizer = Tokenizer::from_file(tokenizer_file)?;
        // Never the file's own settings: they pad every input to 8,000 tokens, and one pair at that length passed 3.5 GB
        // within a second and, left alone, froze a 16 GB machine (2026-11-01).
        tokenizer.with_padding(None);
        tokenizer.with_truncation(Some(TruncationParams {
            max_length: MAX_PAIR_TOKENS,
            ..TruncationParams::default()
        }))?;
        Ok(Self {
            session: cpu_session(model_file, None)?,
            tokenizer,
        })
    }

    fn score_pair(&mut self, query: &str, text: &str) -> Result<f32, EmbedError> {
        let encoding = self.tokenizer.encode((query, text), true)?;
        let tokens = encoding.len();
        let flat = |ids: &[u32]| ids.iter().map(|&id| i64::from(id)).collect::<Vec<i64>>();
        let inputs = ort::inputs![
            "input_ids" => Tensor::from_array(([1, tokens], flat(encoding.get_ids()))).map_err(runtime)?,
            "attention_mask" => Tensor::from_array(([1, tokens], flat(encoding.get_attention_mask()))).map_err(runtime)?,
        ];
        let outputs = self.session.run(inputs).map_err(runtime)?;
        let output = outputs
            .get(OUTPUT)
            .ok_or_else(|| EmbedError::Output(format!("no `{OUTPUT}` output")))?;
        let (_, logits) = output.try_extract_tensor::<f32>().map_err(runtime)?;
        match logits {
            [logit] => Ok(1.0 / (1.0 + (-logit).exp())),
            _ => Err(EmbedError::Output(format!("{} logits for one pair", logits.len()))),
        }
    }
}

impl TextReranker for Reranker {
    fn score(&mut self, query: &str, texts: &[String]) -> Result<Vec<f32>, EmbedError> {
        texts.iter().map(|text| self.score_pair(query, text)).collect()
    }
}
