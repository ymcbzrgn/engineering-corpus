//! Text embedding with ONNX Runtime (CPU by default, optional CUDA behind the `cuda` cargo feature).
//!
//! The model is granite-embedding-english-r2 (Apache-2.0, 768 dimensions, CLS pooling, no prompts). IBM ships no
//! ONNX, so the files are Teradata's export, pinned to a revision: on 256 chunks its fp32 graph gave the same vectors as
//! IBM's PyTorch model, cosine 1.0000 at the minimum (`bakeoff/onnx_parity.py`). The graph ends in the pooled unit
//! vector. CPU sessions are pinned to the CPU because ort's default device policy registers CoreML on macOS, and
//! CoreML's buffers for changing batch shapes pushed indexing past 28 GB of memory. When built with `--features cuda`,
//! `Embedder` registers ONNX Runtime's CUDA execution provider (`ort::ep::CUDA`, MIT/Apache-2.0; ONNX Runtime CUDA EP,
//! MIT) and falls back to the CPU if CUDA is unavailable, unless `ENGINEERING_CORPUS_EMBED_DEVICE=cuda` demands a GPU.

use std::fmt;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, PoisonError};

use ort::environment::Environment;
use ort::session::Session;
use ort::session::builder::{AutoDevicePolicy, GraphOptimizationLevel};
use ort::value::Tensor;
use tokenizers::{Encoding, PaddingParams, PaddingStrategy, Tokenizer, TruncationParams};

/// The embedding budget per chunk, header included. The model takes 8,192 tokens; the bake-off's chunks were cut at
/// 1,024.
pub const MAX_TOKENS: usize = 1024;
/// Output dimensions of granite-embedding-english-r2.
pub const EMBED_DIM: usize = 768;
/// The best cosine similarity below which a search answers `no_strong_match`, on the 12-repo bake-off index.
/// Calibrated for this model on the training queries by `bakeoff/abstain.py` (2026-10-29): the highest value that flags
/// at most 5% of answerable queries. On the gate it flagged all 7 no-answer queries and 12 of 133 answerable ones. An
/// index of another size or breadth needs another line, which `abstain` derives from this one; this stays its
/// anchor and what stands when the index cannot be calibrated.
pub const NO_MATCH_BELOW: f32 = 0.8298;
const MODEL_REPO: &str = "Teradata/granite-embedding-english-r2";
const MODEL_REVISION: &str = "cb87d70caafcbb4b13471cee19238c50d2548a7f";
const MODEL_FILE: &str = "onnx/model-fp32.onnx";
/// What one CPU model call may carry: its rows times its longest row, in tokens. Time and attention memory grow with
/// it, so it bounds a call whatever the chunks' lengths: 4 rows of 570 tokens (this corpus's typical chunk), 2 of
/// 1,024, 16 of 150. On the 12-repo export an M2 ran fastest at 2 to 4 rows and 15% slower at 8 (2026-11-11).
const BATCH_TOKENS: usize = 2_400;
/// The most rows in one CPU call, so a run of tiny chunks does not make a huge batch.
const MAX_BATCH_ROWS: usize = 32;
/// What one CUDA model call may carry: 16 rows of 1,024 tokens, ~28 rows of 570 tokens, or 64 rows of 256 tokens.
/// Keeps peak fp32 attention + arena memory around 5-6 GB (fits comfortably on 16-24 GB GPUs) while saturating Tensor
/// Cores. Overridable via [`BATCH_TOKENS_ENV`].
pub const GPU_BATCH_TOKENS: usize = 16_384;
/// The most rows in one CUDA call. Overridable via [`MAX_BATCH_ROWS_ENV`].
pub const GPU_MAX_BATCH_ROWS: usize = 128;
/// Texts tokenized at once when counting lengths, so a big repo's encodings are never all in memory.
const TOKENIZE_SLICE: usize = 256;
/// The model's padding token. Padded positions are masked out by the attention mask.
const PAD_TOKEN: &str = "[PAD]";
/// The graph's only output: one unit vector per input.
const OUTPUT: &str = "sentence_embedding";
/// Bump when tokenization, truncation or pooling changes: stored vectors then stop matching and are embedded again,
/// though the model files are the same.
const PIPELINE_VERSION: u32 = 1;

#[derive(Debug)]
pub enum EmbedError {
    /// A model file could not be fetched from Hugging Face or the cache.
    Download(String),
    LocalFile(std::io::Error),
    /// ONNX Runtime could not build the session or run the model.
    Runtime(String),
    Tokenizer(tokenizers::Error),
    /// The model returned an output of the wrong shape, or none.
    Output(String),
}

impl fmt::Display for EmbedError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Download(msg) => write!(f, "model download: {msg}"),
            Self::LocalFile(err) => write!(f, "local model: {err}"),
            Self::Runtime(msg) => write!(f, "onnx runtime: {msg}"),
            Self::Tokenizer(err) => write!(f, "tokenizer: {err}"),
            Self::Output(msg) => write!(f, "model output: {msg}"),
        }
    }
}

impl std::error::Error for EmbedError {}

impl From<tokenizers::Error> for EmbedError {
    fn from(err: tokenizers::Error) -> Self {
        Self::Tokenizer(err)
    }
}

pub(crate) fn local_model_file(directory: &Path, name: &str) -> Result<PathBuf, EmbedError> {
    let path = directory.join(name);
    if path.is_file() {
        return Ok(path);
    }
    Err(EmbedError::LocalFile(std::io::Error::new(
        std::io::ErrorKind::NotFound,
        format!("missing model artifact {}", path.display()),
    )))
}

pub(crate) fn runtime<R>(err: ort::Error<R>) -> EmbedError {
    EmbedError::Runtime(err.to_string())
}

/// Environment variable selecting the embedding device: `auto` (default: CUDA when compiled with `cuda` and a GPU is
/// reachable, else CPU), `cpu` (always CPU), or `cuda` (require CUDA and fail fast instead of falling back).
pub const DEVICE_ENV: &str = "ENGINEERING_CORPUS_EMBED_DEVICE";
/// Environment variable selecting CUDA's `use_tf32` option (`1`/`true` by default, or `0`/`false` for strict IEEE fp32).
pub const TF32_ENV: &str = "ENGINEERING_CORPUS_EMBED_TF32";
/// Environment variable selecting the CUDA device index (non-negative integer, default `0`).
pub const CUDA_DEVICE_ID_ENV: &str = "ENGINEERING_CORPUS_CUDA_DEVICE_ID";
/// Environment variable overriding the per-call token budget (`BATCH_TOKENS` on CPU, `GPU_BATCH_TOKENS` on CUDA).
pub const BATCH_TOKENS_ENV: &str = "ENGINEERING_CORPUS_EMBED_BATCH_TOKENS";
/// Environment variable overriding the per-call row cap (`MAX_BATCH_ROWS` on CPU, `GPU_MAX_BATCH_ROWS` on CUDA).
pub const MAX_BATCH_ROWS_ENV: &str = "ENGINEERING_CORPUS_EMBED_MAX_BATCH_ROWS";
/// Upper bound accepted for `BATCH_TOKENS_ENV` so a typo cannot ask for gigabytes of attention buffers.
const MAX_CONFIG_BATCH_TOKENS: usize = 262_144;
/// Upper bound accepted for `MAX_BATCH_ROWS_ENV`.
const MAX_CONFIG_BATCH_ROWS: usize = 2_048;

/// Which execution backend the caller requested for embedding.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DeviceRequest {
    /// Try CUDA when built with `--features cuda`, falling back to CPU with a notice on stderr if unavailable.
    Auto,
    /// Always run on CPU, even when built with `--features cuda` (used for CPU-vs-GPU parity checks).
    Cpu,
    /// Require CUDA; return an error rather than silently falling back to CPU on a rented GPU.
    Cuda,
}

/// Which execution backend an [`Embedder`] session actually initialized on.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EmbedBackend {
    Cpu,
    Cuda,
}

impl EmbedBackend {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Cpu => "cpu",
            Self::Cuda => "cuda",
        }
    }
}

/// Runtime tuning for [`Embedder::granite_with_config`], usually read from environment variables via
/// [`EmbedConfig::from_env`].
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct EmbedConfig {
    pub device: DeviceRequest,
    /// Passed to ONNX Runtime CUDA EP's `use_tf32` option (enabled by default in ORT 1.18+).
    pub use_tf32: bool,
    /// CUDA device ordinal (`device_id` in ORT CUDA EP).
    pub cuda_device_id: i32,
    /// Optional token-budget override; `None` selects `GPU_BATCH_TOKENS` on CUDA and `BATCH_TOKENS` on CPU.
    pub batch_tokens: Option<usize>,
    /// Optional row-cap override; `None` selects `GPU_MAX_BATCH_ROWS` on CUDA and `MAX_BATCH_ROWS` on CPU.
    pub max_batch_rows: Option<usize>,
}

impl Default for EmbedConfig {
    fn default() -> Self {
        Self {
            device: DeviceRequest::Auto,
            use_tf32: true,
            cuda_device_id: 0,
            batch_tokens: None,
            max_batch_rows: None,
        }
    }
}

fn parse_device_request(value: Option<&str>) -> Option<DeviceRequest> {
    let text = value.map(str::trim).filter(|text| !text.is_empty())?;
    if text.eq_ignore_ascii_case("auto") {
        Some(DeviceRequest::Auto)
    } else if text.eq_ignore_ascii_case("cpu") {
        Some(DeviceRequest::Cpu)
    } else if text.eq_ignore_ascii_case("cuda") || text.eq_ignore_ascii_case("gpu") {
        Some(DeviceRequest::Cuda)
    } else {
        None
    }
}

fn parse_bool_flag(value: Option<&str>) -> Option<bool> {
    let text = value.map(str::trim).filter(|text| !text.is_empty())?;
    if text == "1" || text.eq_ignore_ascii_case("true") || text.eq_ignore_ascii_case("yes") {
        Some(true)
    } else if text == "0" || text.eq_ignore_ascii_case("false") || text.eq_ignore_ascii_case("no") {
        Some(false)
    } else {
        None
    }
}

fn parse_bounded_usize(value: Option<&str>, min: usize, max: usize) -> Option<usize> {
    let text = value.map(str::trim).filter(|text| !text.is_empty())?;
    if !text.bytes().all(|byte| byte.is_ascii_digit()) {
        return None;
    }
    text.parse::<usize>().ok().filter(|n| (min..=max).contains(n))
}

fn parse_device_id(value: Option<&str>) -> Option<i32> {
    let text = value.map(str::trim).filter(|text| !text.is_empty())?;
    if !text.bytes().all(|byte| byte.is_ascii_digit()) {
        return None;
    }
    text.parse::<i32>().ok().filter(|&id| (0..=64).contains(&id))
}

fn env_lossy(name: &str) -> Option<String> {
    std::env::var_os(name).map(|raw| raw.to_string_lossy().into_owned())
}

impl EmbedConfig {
    /// Reads embedding runtime settings from environment variables. Any invalid value is reported once on stderr and
    /// ignored (stdout belongs to the MCP protocol).
    pub fn from_env() -> Self {
        let mut config = Self::default();
        if let Some(raw) = env_lossy(DEVICE_ENV)
            && !raw.trim().is_empty()
        {
            match parse_device_request(Some(&raw)) {
                Some(device) => config.device = device,
                None => {
                    eprintln!("engineering-corpus: ignoring {DEVICE_ENV}={raw:?}: expected `auto`, `cpu`, or `cuda`")
                }
            }
        }
        if let Some(raw) = env_lossy(TF32_ENV)
            && !raw.trim().is_empty()
        {
            match parse_bool_flag(Some(&raw)) {
                Some(tf32) => config.use_tf32 = tf32,
                None => {
                    eprintln!("engineering-corpus: ignoring {TF32_ENV}={raw:?}: expected `1`/`0` or `true`/`false`")
                }
            }
        }
        if let Some(raw) = env_lossy(CUDA_DEVICE_ID_ENV)
            && !raw.trim().is_empty()
        {
            match parse_device_id(Some(&raw)) {
                Some(id) => config.cuda_device_id = id,
                None => eprintln!("engineering-corpus: ignoring {CUDA_DEVICE_ID_ENV}={raw:?}: expected 0..=64"),
            }
        }
        if let Some(raw) = env_lossy(BATCH_TOKENS_ENV)
            && !raw.trim().is_empty()
        {
            match parse_bounded_usize(Some(&raw), MAX_TOKENS, MAX_CONFIG_BATCH_TOKENS) {
                Some(tokens) => config.batch_tokens = Some(tokens),
                None => eprintln!(
                    "engineering-corpus: ignoring {BATCH_TOKENS_ENV}={raw:?}: expected {MAX_TOKENS}..={MAX_CONFIG_BATCH_TOKENS}"
                ),
            }
        }
        if let Some(raw) = env_lossy(MAX_BATCH_ROWS_ENV)
            && !raw.trim().is_empty()
        {
            match parse_bounded_usize(Some(&raw), 1, MAX_CONFIG_BATCH_ROWS) {
                Some(rows) => config.max_batch_rows = Some(rows),
                None => eprintln!(
                    "engineering-corpus: ignoring {MAX_BATCH_ROWS_ENV}={raw:?}: expected 1..={MAX_CONFIG_BATCH_ROWS}"
                ),
            }
        }
        config
    }

    fn effective_batch(&self, backend: EmbedBackend) -> (usize, usize) {
        let (default_tokens, default_rows) = match backend {
            EmbedBackend::Cpu => (BATCH_TOKENS, MAX_BATCH_ROWS),
            EmbedBackend::Cuda => (GPU_BATCH_TOKENS, GPU_MAX_BATCH_ROWS),
        };
        (
            self.batch_tokens.unwrap_or(default_tokens),
            self.max_batch_rows.unwrap_or(default_rows),
        )
    }
}

/// An ONNX session for `file`, using the CUDA execution provider (`ort::ep::CUDA`, MIT/Apache-2.0; ONNX Runtime CUDA
/// EP, MIT). Uses `SameAsRequested` arena growth because [`plan_batches_with_budget`] sends the longest batch first,
/// bounding peak GPU allocation on batch #1 without power-of-two oversizing.
#[cfg(feature = "cuda")]
fn cuda_session(file: impl AsRef<Path>, use_tf32: bool, device_id: i32) -> Result<Session, EmbedError> {
    let ep = ort::ep::CUDA::default()
        .with_device_id(device_id)
        .with_tf32(use_tf32)
        .with_arena_extend_strategy(ort::ep::ArenaExtendStrategy::SameAsRequested)
        .build()
        .error_on_failure();
    Session::builder(&onnx_environment()?)
        .map_err(runtime)?
        .with_optimization_level(GraphOptimizationLevel::Level3)
        .map_err(runtime)?
        .with_execution_providers([ep])
        .map_err(runtime)?
        .commit_from_file(file.as_ref())
        .map_err(runtime)
}

/// Builds an embedding session according to `config`: CUDA when compiled with `cuda` and available, falling back to CPU
/// under [`DeviceRequest::Auto`] with a notice on stderr, or failing fast under [`DeviceRequest::Cuda`].
fn embedding_session(file: &Path, config: EmbedConfig) -> Result<(Session, EmbedBackend), EmbedError> {
    match config.device {
        DeviceRequest::Cpu => Ok((cpu_session(file, embedder_threads_here())?, EmbedBackend::Cpu)),
        DeviceRequest::Cuda => {
            #[cfg(feature = "cuda")]
            {
                Ok((
                    cuda_session(file, config.use_tf32, config.cuda_device_id)?,
                    EmbedBackend::Cuda,
                ))
            }
            #[cfg(not(feature = "cuda"))]
            {
                let _ = file;
                Err(EmbedError::Runtime(
                    "CUDA requested, but corpus-core was built without the `cuda` cargo feature".to_owned(),
                ))
            }
        }
        DeviceRequest::Auto => {
            #[cfg(feature = "cuda")]
            {
                match cuda_session(file, config.use_tf32, config.cuda_device_id) {
                    Ok(session) => Ok((session, EmbedBackend::Cuda)),
                    Err(err) => {
                        eprintln!("engineering-corpus: CUDA unavailable ({err}); falling back to CPU");
                        Ok((cpu_session(file, embedder_threads_here())?, EmbedBackend::Cpu))
                    }
                }
            }
            #[cfg(not(feature = "cuda"))]
            {
                Ok((cpu_session(file, embedder_threads_here())?, EmbedBackend::Cpu))
            }
        }
    }
}

/// An ONNX session for `file`, kept on the CPU: the default policy would register CoreML on macOS (see the module docs).
/// With `intra_threads` the session uses that many threads and its workers do not spin-wait between operators: on an
/// Apple M2 that was 26% faster than the runtime's own choice, and the vectors are the same.
pub(crate) fn cpu_session(file: impl AsRef<Path>, intra_threads: Option<usize>) -> Result<Session, EmbedError> {
    let mut builder = Session::builder(&onnx_environment()?)
        .map_err(runtime)?
        .with_auto_device(AutoDevicePolicy::PreferCPU)
        .map_err(runtime)?
        .with_optimization_level(GraphOptimizationLevel::Level3)
        .map_err(runtime)?;
    if let Some(threads) = intra_threads {
        builder = builder
            .with_intra_threads(threads)
            .map_err(runtime)?
            .with_intra_op_spinning(false)
            .map_err(runtime)?;
    }
    builder.commit_from_file(file.as_ref()).map_err(runtime)
}

/// The environment variable that sets the embedder's thread count: a number from 1 to 256, or `default` for the
/// runtime's own choice. Anything else is reported on stderr and ignored.
pub const THREADS_ENV: &str = "ENGINEERING_CORPUS_EMBED_THREADS";
/// The most threads the setting accepts. No machine has more cores; a larger number is a typo.
const MAX_THREADS: usize = 256;
/// Cores the embedder leaves to the rest of the machine on Apple silicon.
const CORES_LEFT_FREE: usize = 2;
/// The rule applies from this many cores up: every Apple silicon Mac has at least 8.
const MIN_CORES_FOR_RULE: usize = 6;

/// What `THREADS_ENV` says.
#[derive(Debug, PartialEq, Eq)]
enum ThreadSetting {
    Unset,
    /// `default`: the runtime's own choice, whatever the machine.
    RuntimeDefault,
    Threads(usize),
    Invalid,
}

fn read_thread_setting(value: Option<&str>) -> ThreadSetting {
    let Some(text) = value.map(str::trim).filter(|text| !text.is_empty()) else {
        return ThreadSetting::Unset;
    };
    if text.eq_ignore_ascii_case("default") {
        return ThreadSetting::RuntimeDefault;
    }
    // Digits only: `+4`, `-1`, `6.5` and `0x6` are mistakes, not numbers.
    if !text.bytes().all(|byte| byte.is_ascii_digit()) {
        return ThreadSetting::Invalid;
    }
    match text.parse::<usize>() {
        Ok(threads) if (1..=MAX_THREADS).contains(&threads) => ThreadSetting::Threads(threads),
        _ => ThreadSetting::Invalid,
    }
}

/// The threads the embedder's session uses, or `None` for the runtime's own choice (its default: every core, with the
/// workers spinning between operators).
///
/// On Apple silicon the engine leaves two cores to the system: with spin-wait off, an M2 (4 performance and 4 efficiency
/// cores) embedded 26% faster on 6 threads than on the default 8, 17% faster on 5, 9% on 8 and 6% on 4 (two rounds, 256
/// chunks, vectors identical). That is one chip. The rule is "cores minus two" because it is what the data show
/// and needs no per-chip table; other systems keep the runtime's choice. `THREADS_ENV` overrides either, so anyone can
/// tune it.
fn embedder_threads(cores: usize, apple_silicon: bool, setting: &ThreadSetting) -> Option<usize> {
    match setting {
        ThreadSetting::Threads(threads) => Some(*threads),
        ThreadSetting::RuntimeDefault => None,
        ThreadSetting::Unset | ThreadSetting::Invalid => {
            (apple_silicon && cores >= MIN_CORES_FOR_RULE).then(|| cores - CORES_LEFT_FREE)
        }
    }
}

/// `embedder_threads` for this machine and environment. A setting that is not valid is said once on stderr and
/// ignored; stdout belongs to the MCP protocol.
fn embedder_threads_here() -> Option<usize> {
    // Not valid UTF-8 reads as text no setting accepts, so it is reported like any other bad value.
    let value = std::env::var_os(THREADS_ENV).map(|raw| raw.to_string_lossy().into_owned());
    let setting = read_thread_setting(value.as_deref());
    if setting == ThreadSetting::Invalid {
        eprintln!(
            "engineering-corpus: ignoring {THREADS_ENV}={:?}: expected a number from 1 to {MAX_THREADS}, or `default`",
            value.as_deref().unwrap_or_default()
        );
    }
    let cores = std::thread::available_parallelism().map_or(0, std::num::NonZeroUsize::get);
    embedder_threads(cores, cfg!(all(target_os = "macos", target_arch = "aarch64")), &setting)
}

/// ONNX Runtime allows one environment per process, so every session shares this one. The library itself is loaded at
/// run time from `ORT_DYLIB_PATH`, which the Python package points at the onnxruntime wheel's copy.
pub fn onnx_environment() -> Result<Environment, EmbedError> {
    static ENVIRONMENT: Mutex<Option<Environment>> = Mutex::new(None);
    let mut slot = ENVIRONMENT.lock().unwrap_or_else(PoisonError::into_inner);
    if let Some(environment) = slot.as_ref() {
        return Ok(environment.clone());
    }
    // With `load-dynamic`, ort panics when it cannot load the library, and the panic took the MCP server down; loaded
    // here first, a failure is an error the caller can report.
    let library = onnx_library();
    let environment = ort::init_from(&library)
        .map_err(|err| {
            EmbedError::Runtime(format!(
                "cannot load ONNX Runtime from {}: {err} (the engineering_corpus package sets ORT_DYLIB_PATH from \
                 the onnxruntime wheel; install onnxruntime, or set ORT_DYLIB_PATH to its libonnxruntime library)",
                library.display()
            ))
        })?
        .build()
        .map_err(runtime)?;
    *slot = Some(environment.clone());
    Ok(environment)
}

/// Where ort itself would look for ONNX Runtime: `ORT_DYLIB_PATH`, else the platform's library name on the default
/// search path.
fn onnx_library() -> PathBuf {
    match std::env::var_os("ORT_DYLIB_PATH") {
        Some(path) if !path.is_empty() => PathBuf::from(path),
        _ => PathBuf::from(format!(
            "{}onnxruntime{}",
            std::env::consts::DLL_PREFIX,
            std::env::consts::DLL_SUFFIX
        )),
    }
}

/// What indexing and search need from an embedding model. Tests use a small deterministic fake.
pub trait TextEmbedder {
    fn dim(&self) -> usize;
    fn max_tokens(&self) -> usize;
    fn count_tokens(&self, text: &str) -> Result<usize, EmbedError>;
    fn embed_documents(&mut self, texts: &[String]) -> Result<Vec<Vec<f32>>, EmbedError>;
    fn embed_query(&mut self, query: &str) -> Result<Vec<f32>, EmbedError>;
    /// What makes a vector reproducible: the model, its files' revision and how text reaches it. Stored vectors are
    /// reused only under the same profile.
    fn profile(&self) -> &str;
}

pub struct Embedder {
    session: Session,
    /// Pads each batch to its longest input and cuts inputs at [`MAX_TOKENS`]: what the model sees.
    tokenizer: Tokenizer,
    /// The same tokenizer with no truncation or padding, so a chunk over budget is counted as such.
    counter: Tokenizer,
    profile: String,
    backend: EmbedBackend,
    batch_tokens: usize,
    max_batch_rows: usize,
}

impl Embedder {
    /// Loads granite-embedding-english-r2, downloading it into `cache_dir` on first use (about 600 MB). Runtime device,
    /// TF32 and batching options come from [`EmbedConfig::from_env`].
    pub fn granite(cache_dir: PathBuf) -> Result<Self, EmbedError> {
        Self::granite_with_config(cache_dir, EmbedConfig::from_env())
    }

    /// Loads granite-embedding-english-r2 with an explicit [`EmbedConfig`].
    pub fn granite_with_config(cache_dir: PathBuf, config: EmbedConfig) -> Result<Self, EmbedError> {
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
        Self::from_files(&fetch(MODEL_FILE)?, &fetch("tokenizer.json")?, config)
    }

    /// Load the pinned Granite artifacts from a local model directory without using hf-hub.
    pub fn granite_local(directory: &Path) -> Result<Self, EmbedError> {
        Self::from_files(
            &local_model_file(directory, MODEL_FILE)?,
            &local_model_file(directory, "tokenizer.json")?,
            EmbedConfig::from_env(),
        )
    }

    fn from_files(model_file: &Path, tokenizer_file: &Path, config: EmbedConfig) -> Result<Self, EmbedError> {
        let profile = granite_profile();
        let counter = Tokenizer::from_file(tokenizer_file)?;

        let mut tokenizer = counter.clone();
        let pad_id = tokenizer
            .token_to_id(PAD_TOKEN)
            .ok_or_else(|| tokenizers::Error::from(format!("the vocabulary has no {PAD_TOKEN} token")))?;
        tokenizer.with_padding(Some(PaddingParams {
            strategy: PaddingStrategy::BatchLongest,
            pad_id,
            pad_token: PAD_TOKEN.to_owned(),
            ..PaddingParams::default()
        }));
        tokenizer.with_truncation(Some(TruncationParams {
            max_length: MAX_TOKENS,
            ..TruncationParams::default()
        }))?;

        let (session, backend) = embedding_session(model_file, config)?;
        let (batch_tokens, max_batch_rows) = config.effective_batch(backend);
        Ok(Self {
            session,
            tokenizer,
            counter,
            profile,
            backend,
            batch_tokens,
            max_batch_rows,
        })
    }

    /// Which backend (`Cpu` or `Cuda`) this session is running on.
    pub fn backend(&self) -> EmbedBackend {
        self.backend
    }

    /// Effective per-call token budget.
    pub fn batch_tokens(&self) -> usize {
        self.batch_tokens
    }

    /// Effective per-call row cap.
    pub fn max_batch_rows(&self) -> usize {
        self.max_batch_rows
    }

    /// The tokens the model sees for each text: its count, cut at [`MAX_TOKENS`].
    fn lengths_seen(&self, texts: &[String]) -> Result<Vec<usize>, EmbedError> {
        let mut lengths = Vec::with_capacity(texts.len());
        for slice in texts.chunks(TOKENIZE_SLICE) {
            let encodings = self
                .counter
                .encode_batch(slice.iter().map(String::as_str).collect::<Vec<&str>>(), true)?;
            lengths.extend(encodings.iter().map(|encoding| encoding.len().min(MAX_TOKENS)));
        }
        Ok(lengths)
    }

    /// Embeds one batch.
    fn run(&mut self, texts: Vec<&str>) -> Result<Vec<Vec<f32>>, EmbedError> {
        if texts.is_empty() {
            return Ok(Vec::new());
        }
        let encodings = self.tokenizer.encode_batch(texts, true)?;
        let rows = encodings.len();
        let cols = encodings.first().map_or(0, Encoding::len);
        let flat = |field: fn(&Encoding) -> &[u32]| -> Vec<i64> {
            encodings
                .iter()
                .flat_map(|encoding| field(encoding).iter().map(|&id| i64::from(id)))
                .collect()
        };
        let inputs = ort::inputs![
            "input_ids" => Tensor::from_array(([rows, cols], flat(Encoding::get_ids))).map_err(runtime)?,
            "attention_mask" => Tensor::from_array(([rows, cols], flat(Encoding::get_attention_mask))).map_err(runtime)?,
        ];
        let outputs = self.session.run(inputs).map_err(runtime)?;
        let output = outputs
            .get(OUTPUT)
            .ok_or_else(|| EmbedError::Output(format!("no `{OUTPUT}` output")))?;
        let (shape, vectors) = output.try_extract_tensor::<f32>().map_err(runtime)?;
        let expected = [rows, EMBED_DIM].map(|n| n as i64);
        if shape[..] != expected[..] {
            return Err(EmbedError::Output(format!(
                "shape {:?}, expected {expected:?}",
                &shape[..]
            )));
        }
        let (vectors, _) = vectors.as_chunks::<EMBED_DIM>();
        Ok(vectors.iter().map(|vector| vector.to_vec()).collect())
    }
}

/// Lightweight tokenizer-only handle for granite-embedding-english-r2: downloads or reads `tokenizer.json` without
/// loading ONNX Runtime or the 600 MB model weights. Used by shard export when only token counting and chunking run.
pub struct GraniteTokenizer {
    counter: Tokenizer,
    profile: String,
}

impl GraniteTokenizer {
    pub fn load(cache_dir: PathBuf) -> Result<Self, EmbedError> {
        let repo = hf_hub::api::sync::ApiBuilder::from_cache(hf_hub::Cache::new(cache_dir))
            .build()
            .map_err(|err| EmbedError::Download(err.to_string()))?
            .repo(hf_hub::Repo::with_revision(
                MODEL_REPO.to_owned(),
                hf_hub::RepoType::Model,
                MODEL_REVISION.to_owned(),
            ));
        let tokenizer_file = repo
            .get("tokenizer.json")
            .map_err(|err| EmbedError::Download(format!("tokenizer.json: {err}")))?;
        Self::from_file(&tokenizer_file)
    }

    pub fn load_local(directory: &Path) -> Result<Self, EmbedError> {
        Self::from_file(&local_model_file(directory, "tokenizer.json")?)
    }

    fn from_file(tokenizer_file: &Path) -> Result<Self, EmbedError> {
        let counter = Tokenizer::from_file(tokenizer_file)?;
        Ok(Self {
            counter,
            profile: granite_profile(),
        })
    }
}

impl TextEmbedder for GraniteTokenizer {
    fn dim(&self) -> usize {
        EMBED_DIM
    }

    fn max_tokens(&self) -> usize {
        MAX_TOKENS
    }

    fn count_tokens(&self, text: &str) -> Result<usize, EmbedError> {
        Ok(self.counter.encode(text, true)?.len())
    }

    fn embed_documents(&mut self, _texts: &[String]) -> Result<Vec<Vec<f32>>, EmbedError> {
        Err(EmbedError::Runtime(
            "tokenizer-only handle cannot embed documents; load Embedder instead".to_owned(),
        ))
    }

    fn embed_query(&mut self, _query: &str) -> Result<Vec<f32>, EmbedError> {
        Err(EmbedError::Runtime(
            "tokenizer-only handle cannot embed queries; load Embedder instead".to_owned(),
        ))
    }

    fn profile(&self) -> &str {
        &self.profile
    }
}

/// What makes granite's vectors reproducible: the model, its files' revision and how text reaches it. Known without
/// loading the model, so a data folder's index can be checked against it.
pub fn granite_profile() -> String {
    format!("{MODEL_REPO}@{MODEL_REVISION}/{MODEL_FILE} max {MAX_TOKENS} tokens, pipeline {PIPELINE_VERSION}")
}

/// Groups texts, given the tokens each one gives the model, into model calls using the CPU budget ([`BATCH_TOKENS`],
/// [`MAX_BATCH_ROWS`]).
#[cfg(test)]
fn plan_batches(lengths: &[usize]) -> Vec<Vec<usize>> {
    plan_batches_with_budget(lengths, BATCH_TOKENS, MAX_BATCH_ROWS)
}

/// Groups texts, given the tokens each one gives the model, into model calls. Longest first, so a call is padded to its
/// first row and wastes almost nothing, and so a call too big for memory fails at the start of a long run, not hours
/// into it. A call takes as many rows as fit in `batch_tokens` at the width of its first row, from one to
/// `max_batch_rows`. Equal lengths keep their input order, so the plan is the same on every run.
fn plan_batches_with_budget(lengths: &[usize], batch_tokens: usize, max_batch_rows: usize) -> Vec<Vec<usize>> {
    let mut order: Vec<usize> = (0..lengths.len()).collect();
    order.sort_by_key(|&i| std::cmp::Reverse(lengths[i]));
    let mut batches = Vec::new();
    let mut rest = order.as_slice();
    while let Some(&first) = rest.first() {
        let rows = (batch_tokens / lengths[first].max(1))
            .clamp(1, max_batch_rows.max(1))
            .min(rest.len());
        let (batch, tail) = rest.split_at(rows);
        batches.push(batch.to_vec());
        rest = tail;
    }
    batches
}

/// Runs `run` on each batch of [`plan_batches_with_budget`] and returns the vectors in the order of `texts`. `run` gets
/// a batch's texts and must return one vector for each: a different number is an error, since a gap would shift later
/// vectors onto the wrong texts.
fn embed_in_batches_with_budget(
    texts: &[String],
    lengths: &[usize],
    batch_tokens: usize,
    max_batch_rows: usize,
    mut run: impl FnMut(Vec<&str>) -> Result<Vec<Vec<f32>>, EmbedError>,
) -> Result<Vec<Vec<f32>>, EmbedError> {
    let mut vectors = vec![Vec::new(); texts.len()];
    for batch in plan_batches_with_budget(lengths, batch_tokens, max_batch_rows) {
        let embedded = run(batch.iter().map(|&i| texts[i].as_str()).collect())?;
        if embedded.len() != batch.len() {
            return Err(EmbedError::Output(format!(
                "{} vectors for a batch of {} texts",
                embedded.len(),
                batch.len()
            )));
        }
        for (&i, vector) in batch.iter().zip(embedded) {
            vectors[i] = vector;
        }
    }
    Ok(vectors)
}

#[cfg(test)]
fn embed_in_batches(
    texts: &[String],
    lengths: &[usize],
    run: impl FnMut(Vec<&str>) -> Result<Vec<Vec<f32>>, EmbedError>,
) -> Result<Vec<Vec<f32>>, EmbedError> {
    embed_in_batches_with_budget(texts, lengths, BATCH_TOKENS, MAX_BATCH_ROWS, run)
}

impl TextEmbedder for Embedder {
    fn dim(&self) -> usize {
        EMBED_DIM
    }

    fn max_tokens(&self) -> usize {
        MAX_TOKENS
    }

    /// Tokens the model would see for `text`, special tokens included, without truncation.
    fn count_tokens(&self, text: &str) -> Result<usize, EmbedError> {
        Ok(self.counter.encode(text, true)?.len())
    }

    /// Calls the model on batches of texts of similar length, since a batch is padded to its longest text: sorted by the
    /// tokens the model sees, which pads under 1% where sorting by bytes padded 17%, and cut by the backend's token
    /// budget (see [`plan_batches_with_budget`]). One model call per batch keeps memory to a single batch. The vectors
    /// come back in input order.
    fn embed_documents(&mut self, texts: &[String]) -> Result<Vec<Vec<f32>>, EmbedError> {
        let lengths = self.lengths_seen(texts)?;
        let (batch_tokens, max_batch_rows) = (self.batch_tokens, self.max_batch_rows);
        embed_in_batches_with_budget(texts, &lengths, batch_tokens, max_batch_rows, |batch| self.run(batch))
    }

    fn embed_query(&mut self, query: &str) -> Result<Vec<f32>, EmbedError> {
        self.run(vec![query])?
            .pop()
            .ok_or_else(|| EmbedError::Output("no vector for the query".to_owned()))
    }

    fn profile(&self) -> &str {
        &self.profile
    }
}

#[cfg(test)]
mod tests {
    use super::{
        BATCH_TOKENS, DeviceRequest, EmbedBackend, EmbedConfig, EmbedError, GPU_BATCH_TOKENS, GPU_MAX_BATCH_ROWS,
        MAX_BATCH_ROWS, MAX_CONFIG_BATCH_TOKENS, MAX_TOKENS, ThreadSetting, embed_in_batches, embedder_threads,
        parse_bool_flag, parse_bounded_usize, parse_device_id, parse_device_request, plan_batches,
        plan_batches_with_budget, read_thread_setting,
    };

    /// A fixed pseudo-random spread of chunk lengths between `low` and `high` tokens.
    fn spread(count: usize, low: usize, high: usize) -> Vec<usize> {
        let mut state = 0x2545_f491_4f6c_dd1d_u64;
        (0..count)
            .map(|_| {
                state = state
                    .wrapping_mul(6_364_136_223_846_793_005)
                    .wrapping_add(1_442_695_040_888_963_407);
                low + (state >> 33) as usize % (high - low + 1)
            })
            .collect()
    }

    fn sizes(plan: &[Vec<usize>]) -> Vec<usize> {
        plan.iter().map(Vec::len).collect()
    }

    #[test]
    fn a_plan_holds_every_text_once_and_longest_first() {
        let lengths = spread(500, 1, 1024);
        let plan = plan_batches(&lengths);
        let order: Vec<usize> = plan.iter().flatten().copied().collect();
        let mut seen = order.clone();
        seen.sort_unstable();
        assert_eq!(seen, (0..lengths.len()).collect::<Vec<_>>());
        assert!(order.windows(2).all(|pair| lengths[pair[0]] >= lengths[pair[1]]));
    }

    #[test]
    fn equal_lengths_keep_their_input_order() {
        assert_eq!(plan_batches(&[7, 7, 7, 7, 7]), [vec![0, 1, 2, 3, 4]]);
        assert_eq!(plan_batches(&[3, 9, 3, 9]), [vec![1, 3, 0, 2]]);
    }

    #[test]
    fn a_call_stays_within_the_token_budget_unless_it_is_one_row() {
        for lengths in [spread(400, 1, 1024), spread(400, 200, 1024), spread(400, 1, 40)] {
            for batch in plan_batches(&lengths) {
                let width = lengths[batch[0]];
                assert!(batch.len() <= MAX_BATCH_ROWS);
                assert!(
                    batch.len() == 1 || batch.len() * width <= BATCH_TOKENS,
                    "{} rows of {width}",
                    batch.len()
                );
            }
        }
    }

    #[test]
    fn typical_chunks_go_four_at_a_time_and_long_and_short_ones_adapt() {
        // This corpus's chunks run about 570 tokens: the batch size the Mac measured fastest.
        assert_eq!(sizes(&plan_batches(&[569; 10])), [4, 4, 2]);
        assert_eq!(sizes(&plan_batches(&[1024; 5])), [2, 2, 1]);
        assert_eq!(sizes(&plan_batches(&[150; 40])), [16, 16, 8]);
    }

    #[test]
    fn a_run_of_tiny_texts_is_capped_and_a_huge_text_gets_a_call_of_its_own() {
        assert_eq!(sizes(&plan_batches(&[5; 100])), [32, 32, 32, 4]);
        assert_eq!(plan_batches(&[10, 5_000, 10]), [vec![1], vec![0, 2]]);
        assert!(plan_batches(&[]).is_empty());
    }

    #[test]
    fn sorting_by_token_count_leaves_almost_no_padding() {
        let lengths = spread(1_000, 200, 1024);
        let padded: usize = plan_batches(&lengths)
            .iter()
            .map(|batch| batch.len() * lengths[batch[0]])
            .sum();
        let real: usize = lengths.iter().sum();
        // Sorting by bytes padded 17% on the 12-repo export; sorting by tokens pads under 2%.
        assert!(padded * 100 <= real * 102, "{padded} padded for {real} real tokens");
    }

    fn fake_vector(text: &str) -> Vec<f32> {
        vec![text.len() as f32, text.bytes().map(f32::from).sum()]
    }

    #[test]
    fn vectors_come_back_in_input_order_whatever_the_batching() {
        let texts: Vec<String> = ["aaa", "b", "cc", "dddd", "eeeee", "ff"].map(str::to_owned).into();
        let lengths: Vec<usize> = texts.iter().map(String::len).collect();
        let mut calls: Vec<Vec<String>> = Vec::new();
        let vectors = embed_in_batches(&texts, &lengths, |batch| {
            calls.push(batch.iter().map(|text| (*text).to_owned()).collect());
            Ok(batch.iter().map(|text| fake_vector(text)).collect())
        })
        .expect("embed");
        assert_eq!(vectors, texts.iter().map(|text| fake_vector(text)).collect::<Vec<_>>());
        // Longest first, and every text went through exactly once.
        assert_eq!(
            calls.first().and_then(|batch| batch.first()).map(String::as_str),
            Some("eeeee")
        );
        assert_eq!(calls.iter().map(Vec::len).sum::<usize>(), texts.len());
    }

    #[test]
    fn a_model_that_returns_too_few_vectors_is_an_error_not_a_gap() {
        let texts = vec!["a".to_owned(), "b".to_owned()];
        let result = embed_in_batches(&texts, &[1, 1], |_| Ok(vec![vec![0.0]]));
        assert!(matches!(result, Err(EmbedError::Output(_))), "{result:?}");
    }

    #[test]
    fn a_failing_batch_stops_the_run_with_its_error() {
        let texts: Vec<String> = (0..40).map(|_| "x".repeat(900)).collect();
        let lengths = vec![900; 40];
        let mut calls = 0;
        let result = embed_in_batches(&texts, &lengths, |_| {
            calls += 1;
            Err(EmbedError::Runtime("out of memory".to_owned()))
        });
        assert!(matches!(result, Err(EmbedError::Runtime(_))), "{result:?}");
        assert_eq!(calls, 1);
    }

    // The embedder's thread count. Measured on one chip, an Apple M2 with 4 performance and 4 efficiency cores:
    // with spin-wait off, 6 threads ran 26% faster than the runtime's default of 8, 5 threads 17%, 8 threads 9%, 4 threads 6%.

    #[test]
    fn apple_silicon_leaves_two_cores_to_the_system() {
        for (cores, threads) in [(8, 6), (10, 8), (12, 10), (16, 14), (6, 4)] {
            assert_eq!(
                embedder_threads(cores, true, &ThreadSetting::Unset),
                Some(threads),
                "{cores} cores"
            );
        }
    }

    #[test]
    fn other_machines_and_small_ones_keep_the_runtimes_own_choice() {
        for (cores, apple_silicon) in [(8, false), (32, false), (5, true), (4, true), (1, true), (0, true)] {
            assert_eq!(
                embedder_threads(cores, apple_silicon, &ThreadSetting::Unset),
                None,
                "{cores} {apple_silicon}"
            );
        }
    }

    #[test]
    fn the_setting_names_a_thread_count_on_any_machine() {
        assert_eq!(embedder_threads(8, false, &ThreadSetting::Threads(4)), Some(4));
        assert_eq!(embedder_threads(8, true, &ThreadSetting::Threads(3)), Some(3));
        assert_eq!(embedder_threads(2, false, &ThreadSetting::Threads(12)), Some(12));
    }

    #[test]
    fn the_word_default_gives_the_runtimes_own_choice_back_even_on_apple_silicon() {
        assert_eq!(embedder_threads(8, true, &ThreadSetting::RuntimeDefault), None);
    }

    #[test]
    fn a_bad_setting_falls_back_on_the_rule() {
        assert_eq!(embedder_threads(8, true, &ThreadSetting::Invalid), Some(6));
        assert_eq!(embedder_threads(8, false, &ThreadSetting::Invalid), None);
    }

    #[test]
    fn the_setting_is_read_strictly() {
        assert_eq!(read_thread_setting(None), ThreadSetting::Unset);
        assert_eq!(read_thread_setting(Some("")), ThreadSetting::Unset);
        assert_eq!(read_thread_setting(Some("  ")), ThreadSetting::Unset);
        assert_eq!(read_thread_setting(Some("4")), ThreadSetting::Threads(4));
        assert_eq!(read_thread_setting(Some(" 12 ")), ThreadSetting::Threads(12));
        assert_eq!(read_thread_setting(Some("256")), ThreadSetting::Threads(256));
        assert_eq!(read_thread_setting(Some("default")), ThreadSetting::RuntimeDefault);
        assert_eq!(read_thread_setting(Some("DEFAULT")), ThreadSetting::RuntimeDefault);
        for bad in [
            "0",
            "-1",
            "+4",
            "6.5",
            "six",
            "257",
            "99999999999999999999",
            "4 5",
            "0x6",
        ] {
            assert_eq!(read_thread_setting(Some(bad)), ThreadSetting::Invalid, "{bad:?}");
        }
    }

    #[test]
    fn gpu_batch_budget_groups_longer_chunks_and_keeps_padding_tiny() {
        let lengths = spread(2_000, 120, MAX_TOKENS);
        let plan = plan_batches_with_budget(&lengths, GPU_BATCH_TOKENS, GPU_MAX_BATCH_ROWS);
        let mut padded = 0usize;
        for batch in &plan {
            let width = lengths[batch[0]];
            assert!(batch.len() <= GPU_MAX_BATCH_ROWS);
            assert!(batch.len() == 1 || batch.len() * width <= GPU_BATCH_TOKENS);
            padded += batch.len() * width;
        }
        let real: usize = lengths.iter().sum();
        assert!(padded * 100 <= real * 102, "{padded} padded for {real} real tokens");
        // At 1,024 tokens, 16,384 token budget schedules 16 rows per call (fits in 16 GB VRAM).
        assert_eq!(
            sizes(&plan_batches_with_budget(
                &[MAX_TOKENS; 35],
                GPU_BATCH_TOKENS,
                GPU_MAX_BATCH_ROWS
            )),
            [16, 16, 3]
        );
    }

    #[test]
    fn embed_config_parsers_accept_valid_values_and_reject_typos() {
        assert_eq!(parse_device_request(Some("auto")), Some(DeviceRequest::Auto));
        assert_eq!(parse_device_request(Some("CPU")), Some(DeviceRequest::Cpu));
        assert_eq!(parse_device_request(Some(" cuda ")), Some(DeviceRequest::Cuda));
        assert_eq!(parse_device_request(Some("gpu")), Some(DeviceRequest::Cuda));
        assert_eq!(parse_device_request(Some("mps")), None);
        assert_eq!(parse_device_request(Some("")), None);

        assert_eq!(parse_bool_flag(Some("1")), Some(true));
        assert_eq!(parse_bool_flag(Some("true")), Some(true));
        assert_eq!(parse_bool_flag(Some("0")), Some(false));
        assert_eq!(parse_bool_flag(Some("FALSE")), Some(false));
        assert_eq!(parse_bool_flag(Some("2")), None);

        assert_eq!(parse_device_id(Some("0")), Some(0));
        assert_eq!(parse_device_id(Some("3")), Some(3));
        assert_eq!(parse_device_id(Some("-1")), None);
        assert_eq!(parse_device_id(Some("99")), None);

        assert_eq!(
            parse_bounded_usize(Some("16384"), MAX_TOKENS, MAX_CONFIG_BATCH_TOKENS),
            Some(16_384)
        );
        assert_eq!(
            parse_bounded_usize(Some("512"), MAX_TOKENS, MAX_CONFIG_BATCH_TOKENS),
            None
        );
        assert_eq!(
            parse_bounded_usize(Some("999999"), MAX_TOKENS, MAX_CONFIG_BATCH_TOKENS),
            None
        );
    }

    #[test]
    fn effective_batch_picks_backend_defaults_and_honours_overrides() {
        let defaults = EmbedConfig::default();
        assert_eq!(
            defaults.effective_batch(EmbedBackend::Cpu),
            (BATCH_TOKENS, MAX_BATCH_ROWS)
        );
        assert_eq!(
            defaults.effective_batch(EmbedBackend::Cuda),
            (GPU_BATCH_TOKENS, GPU_MAX_BATCH_ROWS)
        );
        let custom = EmbedConfig {
            batch_tokens: Some(32_768),
            max_batch_rows: Some(64),
            ..defaults
        };
        assert_eq!(custom.effective_batch(EmbedBackend::Cuda), (32_768, 64));
        assert_eq!(custom.effective_batch(EmbedBackend::Cpu), (32_768, 64));
    }

    #[cfg(not(feature = "cuda"))]
    #[test]
    fn requesting_cuda_without_cuda_feature_fails_clearly() {
        let err = super::embedding_session(
            std::path::Path::new("unused.onnx"),
            EmbedConfig {
                device: DeviceRequest::Cuda,
                ..EmbedConfig::default()
            },
        )
        .expect_err("cuda without feature must fail")
        .to_string();
        assert!(err.contains("cuda"), "{err}");
    }
}
