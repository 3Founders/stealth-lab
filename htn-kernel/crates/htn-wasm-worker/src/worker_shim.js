// worker_shim.js — run an untrusted .wasm module off the page's thread.
//
// The module is instantiated with `{}` as its import object, so it has no imports to abuse. It is
// given 32 MiB of linear memory, its pointers are bounds-checked against the live buffer, and the
// Worker is terminated if it has not answered within 500 ms — a page cannot interrupt a running
// function, so terminating the Worker is the only way to enforce a deadline.
//
// Import this from the page and call `installWasmBridge()` once. After that, the Rust side's
// `run_wasm_sandbox` reaches `globalThis.__htnRunWasm`.

const WORKER_SOURCE = `
self.onmessage = async (event) => {
  const { id, bytes, input, maxMemoryBytes } = event.data;
  try {
    const module = await WebAssembly.instantiate(bytes, {});
    const instance = module.instance ?? module;
    const exports = instance.exports;
    if (!(exports.memory instanceof WebAssembly.Memory)) throw new Error('ABI: no exported memory');
    if (typeof exports.alloc !== 'function') throw new Error('ABI: no exported alloc');
    if (typeof exports.run !== 'function') throw new Error('ABI: no exported run');

    const memory = exports.memory;
    if (memory.buffer.byteLength > maxMemoryBytes) throw new Error('ABI: memory over the cap');

    const inputBytes = new TextEncoder().encode(JSON.stringify(input));
    const inPtr = exports.alloc(inputBytes.length) >>> 0;
    if (inPtr === 0) throw new Error('ABI: alloc returned 0');
    let view = new Uint8Array(memory.buffer);
    if (inPtr + inputBytes.length > view.length) throw new Error('ABI: input is out of bounds');
    view.set(inputBytes, inPtr);

    const packed = exports.run(inPtr, inputBytes.length); // i64 -> BigInt
    const outPtr = Number(packed >> 32n) >>> 0;
    const outLen = Number(packed & 0xFFFFFFFFn) >>> 0;
    view = new Uint8Array(memory.buffer);
    if (outPtr + outLen > view.length) throw new Error('ABI: output is out of bounds');

    const text = new TextDecoder().decode(view.subarray(outPtr, outPtr + outLen));
    self.postMessage({ id, ok: true, output: JSON.parse(text) });
  } catch (error) {
    self.postMessage({ id, ok: false, error: String(error && error.message ? error.message : error) });
  }
};
`;

const MAX_MEMORY_BYTES = 32 * 1024 * 1024;
const TIMEOUT_MS = 500;

let workerUrl = null;

function workerFromBlob() {
  if (workerUrl === null) {
    workerUrl = URL.createObjectURL(new Blob([WORKER_SOURCE], { type: 'text/javascript' }));
  }
  return new Worker(workerUrl);
}

/** Run `bytes` with `input` in a fresh Worker and resolve to the module's JSON output. */
export function runWasm(bytes, input, timeoutMs = TIMEOUT_MS) {
  return new Promise((resolve, reject) => {
    const worker = workerFromBlob();
    const id = (crypto.randomUUID && crypto.randomUUID()) || String(Math.random()).slice(2);
    const timer = setTimeout(() => {
      worker.terminate();
      reject(new Error(`wasm did not answer within ${timeoutMs} ms`));
    }, timeoutMs);

    worker.onmessage = (event) => {
      if (event.data.id !== id) return;
      clearTimeout(timer);
      worker.terminate();
      if (event.data.ok) resolve(event.data.output);
      else reject(new Error(event.data.error));
    };
    worker.onerror = (event) => {
      clearTimeout(timer);
      worker.terminate();
      reject(new Error(event.message || 'the worker failed'));
    };

    worker.postMessage({ id, bytes, input, maxMemoryBytes: MAX_MEMORY_BYTES });
  });
}

/** Install `globalThis.__htnRunWasm`, which the Rust `BrowserHal` calls. */
export function installWasmBridge() {
  globalThis.__htnRunWasm = async (url, inputJson) => {
    const response = await fetch(url);
    if (!response.ok) throw new Error(`fetch ${url} answered ${response.status}`);
    const bytes = await response.arrayBuffer();
    const output = await runWasm(bytes, JSON.parse(inputJson));
    return JSON.stringify(output);
  };
}
