//! A capability-zero `.wasm` sandbox: no imports, a memory cap, fuel, and a wall-clock deadline.
//!
//! ## The ABI
//!
//! Every sanitizer and verifier in Kell is a module with **zero imports** and exactly three
//! exports:
//!
//! ```text
//! memory                      the guest's linear memory
//! alloc(len: u32) -> u32      a buffer of `len` bytes, or 0 on failure
//! run(ptr: u32, len: u32) -> u64   ((out_ptr << 32) | out_len)
//! ```
//!
//! Zero imports is the whole security story. A module that cannot import cannot open a socket,
//! read a file, read the clock or call the host — there is no capability to grant because the
//! linker is empty. That is checked on the compiled module *before* instantiation, and it is a
//! hard refusal rather than a warning.
//!
//! ## The four limits
//!
//! * **Content digest.** If the caller pins a SHA-256, a mismatch is refused before compilation.
//!   A module is identified by what it is, not by the URL it came from.
//! * **Memory.** `StoreLimits::memory_size` caps linear memory (32 MiB by default). A `grow`
//!   beyond it fails inside the guest, so the guest can see the refusal and decide what to do.
//! * **Fuel.** `consume_fuel` bounds total work deterministically: the same module and input
//!   consume the same fuel, which is why fuel is also what the cost meter reads.
//! * **Epoch.** A watchdog thread increments the engine epoch after `timeout_ms`, so a module that
//!   is *waiting* rather than computing still stops. Fuel alone cannot bound wall time, because a
//!   guest can loop on an instruction that costs little fuel and a host that is descheduled.
//!
//! ## Fresh store, every call
//!
//! Each `run` builds a new `Store` and `Instance`. Nothing survives between calls: no globals, no
//! cached memory, no instance reuse. That is deliberate — it makes a call reproducible and makes
//! "the previous step left something behind" impossible.
//!
//! ## One engine per call
//!
//! The `Engine` is also fresh per call, and that is load-bearing. Wasmtime's epoch is
//! *engine-scoped*: with one shared engine and `set_epoch_deadline(1)`, Call A's watchdog
//! (`increment_epoch`) also tripped Call B — a healthy call that happened to be running at that
//! instant. Isolating the engine isolates the clock, so a timeout can only ever stop the call that
//! timed out.
//!
//! The cost is that the compiled module cannot be cached across calls: a `Module` belongs to the
//! engine that compiled it, and reusing one across engines is `unsafe`. This crate forbids `unsafe`,
//! so each call compiles its own module. Compilation of these small verifier modules is a
//! millisecond; correctness over the cache. The digest is still checked on every call, from the
//! exact bytes the host was handed.
//!
//! ## Honest scope
//!
//! Wasmtime is a mature sandbox, but this is a boundary, not a proof. The guest shares the host
//! process; a Wasmtime bug is a host bug. What this buys is that a *malicious module* has no
//! imports to abuse, bounded memory, bounded time and bounded work — and that the host checks the
//! digest of the exact bytes it runs.

use std::sync::mpsc;
use std::time::{Duration, Instant};

use serde_json::Value;
use sha2::{Digest, Sha256};
use wasmtime::{Config, Engine, Linker, Module, Store, StoreLimits, StoreLimitsBuilder};

use crate::HalError;

/// 32 MiB of linear memory per call.
pub const DEFAULT_MAX_MEMORY_BYTES: usize = 32 * 1024 * 1024;
/// 50 million fuel units: generous for arithmetic and text scanning, small enough to bound abuse.
pub const DEFAULT_MAX_FUEL: u64 = 50_000_000;
/// Half a second of wall clock.
pub const DEFAULT_TIMEOUT_MS: u64 = 500;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct SandboxLimits {
    pub max_memory_bytes: usize,
    pub max_fuel: u64,
    pub timeout_ms: u64,
}

impl Default for SandboxLimits {
    fn default() -> Self {
        Self {
            max_memory_bytes: DEFAULT_MAX_MEMORY_BYTES,
            max_fuel: DEFAULT_MAX_FUEL,
            timeout_ms: DEFAULT_TIMEOUT_MS,
        }
    }
}

/// What a call produced, plus what it cost. The fuel figure is the host's measurement of the
/// guest, never something the guest reported.
#[derive(Clone, Debug, PartialEq)]
pub struct SandboxOutcome {
    pub value: Value,
    pub fuel_consumed: u64,
    pub elapsed_ms: u64,
}

pub struct WasmSandbox {
    limits: SandboxLimits,
}

impl WasmSandbox {
    pub fn new(limits: SandboxLimits) -> Result<Self, HalError> {
        Ok(Self { limits })
    }

    fn engine_config() -> Config {
        let mut config = Config::new();
        config.consume_fuel(true);
        config.epoch_interruption(true);
        config
    }

    /// One engine per call.
    ///
    /// Wasmtime's epoch is *engine-scoped*: a shared engine with `set_epoch_deadline(1)` meant Call A's watchdog
    /// (`increment_epoch`) also tripped Call B, a healthy call that happened to be running. A per-call engine makes
    /// the clock per call, which is the property the timeout needs.
    fn engine(&self) -> Result<Engine, HalError> {
        Engine::new(&Self::engine_config()).map_err(|e| HalError::Setup(e.to_string()))
    }

    pub fn limits(&self) -> SandboxLimits {
        self.limits
    }

    /// `sha256` of the exact bytes, lowercase hex. The identity of a module.
    pub fn digest(wasm: &[u8]) -> String {
        let mut hasher = Sha256::new();
        hasher.update(wasm);
        hex::encode(hasher.finalize())
    }

    /// The module's imports, as `module::name`. Empty is the only acceptable answer.
    pub fn module_imports(&self, wasm: &[u8]) -> Result<Vec<String>, HalError> {
        let engine = self.engine()?;
        let module = Self::compiled(&engine, wasm)?;
        Ok(module
            .imports()
            .map(|import| format!("{}::{}", import.module(), import.name()))
            .collect())
    }

    /// Compile for the engine that will run the module. Compilation is host setup, not guest work.
    fn compiled(engine: &Engine, wasm: &[u8]) -> Result<Module, HalError> {
        Module::new(engine, wasm).map_err(|e| HalError::Setup(format!("compile: {e}")))
    }

    /// Run a module and return only its JSON.
    pub fn run(
        &self,
        wasm: &[u8],
        input: &Value,
        expected_sha256: Option<&str>,
    ) -> Result<Value, HalError> {
        Ok(self.run_metered(wasm, input, expected_sha256)?.value)
    }

    /// Run a module on the blocking pool, so a guest that burns its fuel never occupies a runtime
    /// worker.
    ///
    /// This is what a host with a runtime calls. Compilation, execution and the deadline are all
    /// off the async threads: the guest runs inside `spawn_blocking`, and the deadline is a runtime
    /// timer that increments this call's own epoch. No raw OS thread is spawned and no runtime
    /// worker waits on a `join()`.
    pub async fn run_metered_off_thread(
        &self,
        wasm: &[u8],
        input: &Value,
        expected_sha256: Option<&str>,
    ) -> Result<SandboxOutcome, HalError> {
        // `spawn_blocking` and a runtime timer need a runtime. A caller driving this future on a
        // plain executor has none, and the honest answer there is the synchronous path: there is no
        // Tokio worker to block.
        if tokio::runtime::Handle::try_current().is_err() {
            return self.run_metered(wasm, input, expected_sha256);
        }

        let limits = self.limits;
        let wasm = wasm.to_vec();
        let input = input.clone();
        let expected = expected_sha256.map(str::to_string);

        // The timer and the engine are this call's own, so the deadline can only stop this call.
        // It ticks repeatedly rather than once: compilation happens inside this window, and a single
        // tick that lands during compilation would be spent before the store existed, leaving the
        // guest with no deadline at all. `set_epoch_deadline(1)` is relative to the engine's epoch at
        // setup, so the *next* tick after setup is the one that stops the guest.
        let engine = self.engine()?;
        let watchdog_engine = engine.clone();
        let deadline = Duration::from_millis(limits.timeout_ms);
        let watchdog = tokio::spawn(async move {
            loop {
                tokio::time::sleep(deadline).await;
                watchdog_engine.increment_epoch();
            }
        });

        let ran = tokio::task::spawn_blocking(move || {
            let sandbox = WasmSandbox { limits };
            sandbox.execute_metered(&engine, &wasm, &input, expected.as_deref())
        })
        .await;

        // A call that finished first must not be trapped by a timer that fires later.
        watchdog.abort();

        ran.map_err(|e| HalError::Setup(format!("the sandbox task did not finish: {e}")))?
    }

    /// Run a module and report what it cost, measured by the host. For a host with no runtime.
    pub fn run_metered(
        &self,
        wasm: &[u8],
        input: &Value,
        expected_sha256: Option<&str>,
    ) -> Result<SandboxOutcome, HalError> {
        // The engine is per call, so this call's watchdog can only ever trip this call. It ticks
        // until it is told to stand down: one tick spent during compilation would otherwise be a
        // deadline the guest never sees.
        let engine = self.engine()?;
        let watchdog_engine = engine.clone();
        let (stop, wait) = mpsc::channel::<()>();
        let timeout = Duration::from_millis(self.limits.timeout_ms);
        let watchdog = std::thread::spawn(move || {
            while let Err(mpsc::RecvTimeoutError::Timeout) = wait.recv_timeout(timeout) {
                watchdog_engine.increment_epoch();
            }
        });

        let outcome = self.execute_metered(&engine, wasm, input, expected_sha256);

        drop(stop);
        let _ = watchdog.join();
        outcome
    }

    /// The body: digest, compile, instantiate, run, meter. No deadline of its own.
    fn execute_metered(
        &self,
        engine: &Engine,
        wasm: &[u8],
        input: &Value,
        expected_sha256: Option<&str>,
    ) -> Result<SandboxOutcome, HalError> {
        if let Some(expected) = expected_sha256 {
            let actual = Self::digest(wasm);
            if !expected.eq_ignore_ascii_case(&actual) {
                return Err(HalError::DigestMismatch {
                    expected: expected.to_string(),
                    actual,
                });
            }
        }

        // The engine is per call, so this call's watchdog can only ever trip this call.
        let module = Self::compiled(engine, wasm)?;

        let imports: Vec<String> = module
            .imports()
            .map(|import| format!("{}::{}", import.module(), import.name()))
            .collect();
        if !imports.is_empty() {
            return Err(HalError::SandboxCapabilityViolation { imports });
        }

        let input_bytes =
            serde_json::to_vec(input).map_err(|e| HalError::Other(format!("input is not JSON: {e}")))?;

        let mut store = Store::new(
            engine,
            StoreLimitsBuilder::new()
                .memory_size(self.limits.max_memory_bytes)
                .build(),
        );
        store.limiter(|limits| limits);
        store
            .set_fuel(self.limits.max_fuel)
            .map_err(|e| HalError::Setup(e.to_string()))?;
        store.set_epoch_deadline(1);

        let started = Instant::now();
        let result = self.execute(&mut store, &module, &input_bytes);
        let elapsed_ms = started.elapsed().as_millis() as u64;
        let remaining = store.get_fuel().unwrap_or(0);
        let fuel_consumed = self.limits.max_fuel.saturating_sub(remaining);

        Ok(SandboxOutcome {
            value: result?,
            fuel_consumed,
            elapsed_ms,
        })
    }

    fn execute(
        &self,
        store: &mut Store<StoreLimits>,
        module: &Module,
        input: &[u8],
    ) -> Result<Value, HalError> {
        // An empty linker is the capability model: there is nothing to import, so nothing can be.
        let linker: Linker<StoreLimits> = Linker::new(store.engine());
        let instance = linker
            .instantiate(&mut *store, module)
            .map_err(trap)?;

        let memory = instance.get_memory(&mut *store, "memory").ok_or_else(|| {
            HalError::GuestAbi {
                detail: "no exported `memory`".to_string(),
            }
        })?;
        let alloc = instance
            .get_typed_func::<u32, u32>(&mut *store, "alloc")
            .map_err(|_| HalError::GuestAbi {
                detail: "no exported `alloc(i32) -> i32`".to_string(),
            })?;
        let run = instance
            .get_typed_func::<(u32, u32), u64>(&mut *store, "run")
            .map_err(|_| HalError::GuestAbi {
                detail: "no exported `run(i32, i32) -> i64`".to_string(),
            })?;

        if input.len() > u32::MAX as usize {
            return Err(HalError::Other("input is larger than the ABI can address".to_string()));
        }

        let in_ptr = alloc
            .call(&mut *store, input.len() as u32)
            .map_err(trap)? as usize;
        if in_ptr == 0 {
            return Err(HalError::GuestAbi {
                detail: "alloc returned 0 for a non-empty input".to_string(),
            });
        }
        let in_end = in_ptr
            .checked_add(input.len())
            .ok_or_else(|| HalError::SandboxOutOfBounds {
                detail: "input pointer overflow".to_string(),
            })?;
        let size = memory.data_size(&*store);
        if in_end > size {
            return Err(HalError::SandboxOutOfBounds {
                detail: format!("input [{in_ptr}, {in_end}) is outside memory of {size} bytes"),
            });
        }
        memory
            .write(&mut *store, in_ptr, input)
            .map_err(|e| HalError::SandboxOutOfBounds {
                detail: format!("input write: {e}"),
            })?;

        let packed = run
            .call(&mut *store, (in_ptr as u32, input.len() as u32))
            .map_err(trap)?;
        let out_ptr = (packed >> 32) as usize;
        let out_len = (packed & 0xFFFF_FFFF) as usize;

        let size = memory.data_size(&*store);
        let out_end = out_ptr
            .checked_add(out_len)
            .ok_or_else(|| HalError::SandboxOutOfBounds {
                detail: "output pointer overflow".to_string(),
            })?;
        if out_end > size {
            return Err(HalError::SandboxOutOfBounds {
                detail: format!("output [{out_ptr}, {out_end}) is outside memory of {size} bytes"),
            });
        }

        let bytes = &memory.data(&*store)[out_ptr..out_end];
        serde_json::from_slice(bytes).map_err(|e| {
            HalError::GuestJson(format!(
                "{e}; the guest returned: {}",
                String::from_utf8_lossy(bytes)
            ))
        })
    }
}

/// Classify a wasmtime failure. Fuel and epoch both mean "the guest was stopped"; everything else
/// is the guest trapping on its own.
///
/// `Display` on a wasmtime error is only the frame list, and `Debug` captures and symbolizes a
/// backtrace — which costs about a second in a debug build, inside the call we are timing. The
/// root cause carries the actual reason ("all fuel consumed by WebAssembly", "wasm `unreachable`
/// instruction executed") and costs nothing to read.
fn trap(error: wasmtime::Error) -> HalError {
    let reason = error.root_cause().to_string();
    let lower = reason.to_ascii_lowercase();
    if lower.contains("fuel") || lower.contains("epoch") || lower.contains("interrupt") {
        HalError::SandboxExhausted { detail: reason }
    } else {
        HalError::GuestTrap(reason)
    }
}
