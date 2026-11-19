//! A missing ONNX Runtime library is an error the engine can report, not a panic. With `load-dynamic`, ort
//! panics inside `ort::init().build()` when it cannot load the library, which killed the MCP server; the engine loads
//! the library itself first. One test in its own binary, so no other test has loaded ONNX Runtime in this process.

use corpus_core::embed::onnx_environment;

#[test]
fn a_library_that_cannot_be_loaded_is_an_error_with_the_remedy() {
    // SAFETY: the only test in this binary, so no other thread reads the environment.
    unsafe { std::env::set_var("ORT_DYLIB_PATH", "/nonexistent/libonnxruntime.so") };
    let err = onnx_environment()
        .expect_err("a missing library must not load")
        .to_string();
    assert!(err.contains("/nonexistent/libonnxruntime.so"), "{err}");
    assert!(err.contains("ORT_DYLIB_PATH"), "{err}");
    assert!(err.contains("onnxruntime"), "{err}");
    // A second call fails the same way instead of finding a poisoned lock.
    assert!(onnx_environment().is_err());
}
