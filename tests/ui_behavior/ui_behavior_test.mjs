// Behavioral UI test: real app.js (jsdom DOM) against the REAL app handlers
// served by server.py (fake two-GPU inventory, no actual GPU needed).
//
// Checks: device selector population, Save defaults round-trip through the
// settings API, selected-device VRAM display, Test button wiring, and
// per-job device overrides appended to the submission FormData.

import { JSDOM } from "jsdom";
import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const REPO = path.dirname(path.dirname(HERE)); // tests/ui_behavior -> repo root
const PORT = process.env.UI_TEST_PORT || "8791";
const BASE = `http://127.0.0.1:${PORT}`;
const GPU_3060 = "GPU-2aeb82bb-6642-0bb1-4304-c24ebbda745c";
const GPU_1050 = "GPU-60ce4d58-ba50-b3fa-82da-3e51b259e857";

const html = fs.readFileSync(`${REPO}/templates/index.html`, "utf8");
const appJs = fs.readFileSync(`${REPO}/static/js/app.js`, "utf8");

const failures = [];
function check(name, cond, detail = "") {
  if (cond) {
    console.log(`  PASS ${name}`);
  } else {
    failures.push(name + (detail ? ` (${detail})` : ""));
    console.log(`  FAIL ${name} ${detail}`);
  }
}

function wait(condFn, timeoutMs = 15000, label = "condition") {
  const started = Date.now();
  return new Promise((resolve, reject) => {
    const tick = () => {
      let v;
      try { v = condFn(); } catch (e) { v = false; }
      if (v) return resolve(v);
      if (Date.now() - started > timeoutMs) {
        return reject(new Error(`timeout waiting for ${label}`));
      }
      setTimeout(tick, 50);
    };
    tick();
  });
}

// Minimal real-HTTP fetch polyfill bound to the test server.
function realFetch(url, opts = {}) {
  return new Promise((resolve, reject) => {
    const req = http.request(
      BASE + url,
      {
        method: opts.method || "GET",
        headers: opts.headers || {},
      },
      (res) => {
        let body = "";
        res.on("data", (c) => (body += c));
        res.on("end", () =>
          resolve({
            ok: res.statusCode >= 200 && res.statusCode < 300,
            status: res.statusCode,
            text: async () => body,
            json: async () => JSON.parse(body),
          })
        );
      }
    );
    req.on("error", reject);
    if (opts.body) req.write(opts.body);
    req.end();
  });
}

const dom = new JSDOM(html, {
  url: BASE + "/",
  runScripts: "outside-only",
  pretendToBeVisual: true,
});
const { window } = dom;

window.fetch = (url, opts) => realFetch(url, opts);

// Minimal XHR polyfill: records the FormData, then answers 200.
const xhrCalls = [];
class FakeXHR {
  constructor() {
    this.upload = { addEventListener() {} };
    this._listeners = {};
  }
  open(method, url) {
    this._method = method;
    this._url = url;
  }
  addEventListener(ev, fn) {
    this._listeners[ev] = fn;
  }
  send(formData) {
    xhrCalls.push({ method: this._method, url: this._url, formData });
    setTimeout(() => {
      this.status = 200;
      this.responseText = '{"job_id": "ui-test-job"}';
      if (this._listeners.load) this._listeners.load();
    }, 10);
  }
}
window.XMLHttpRequest = FakeXHR;

// jsdom has no EventSource; stub it so the post-upload SSE path can run.
window.EventSource = class {
  constructor() { this.readyState = 0; }
  close() { this.readyState = 2; }
  addEventListener() {}
  onopen() {}
  onmessage() {}
  onerror() {}
};

// Silence jsdom's "not implemented" console spam.
window._virtualConsole = dom.virtualConsole;
dom.virtualConsole.on("jsdomError", () => {});

// Run the real app.js against the parsed DOM.
window.eval(appJs);

const $ = (id) => window.document.getElementById(id);

// A second, isolated DOM where the server reports no usable default. This is
// the invalid-WHISPER_MODEL path: the service stays up, the catalogue is
// served, but nothing may be silently selected or submitted.
async function checkNullDefaultScenario() {
  console.log("\n-- null effective_default (invalid configured default) --");
  const dom2 = new JSDOM(html, {
    url: BASE + "/",
    runScripts: "outside-only",
    pretendToBeVisual: true,
  });
  const w2 = dom2.window;
  const payload = {
    catalogue_version: 1,
    effective_default: null,
    configuration_error: { code: "UNKNOWN_MODEL", message: "WHISPER_MODEL='large-v9' is not in the model catalogue" },
    inventory: { status: "unavailable", inventory_error: { code: "WORKER_NOT_CONFIGURED", message: "no worker" } },
    models: [
      { id: "large-v3-turbo", label: "large-v3-turbo", present: null, download_required: null, aliases: [] },
      { id: "small", label: "small", present: null, download_required: null, aliases: [] },
    ],
    defaults: {
      beam_size: 1, temperature: 0.0, chunk_length: 20, no_speech_threshold: 0.6,
      condition_on_prev: false, min_turn_duration: 1.2, min_silence: 0.7,
      min_cluster_size: 35, min_word_count: 3,
    },
  };
  // Only /api/models is answered; every other call fails so the page cannot
  // accidentally depend on the live server in this scenario.
  w2.fetch = async (url) => {
    if (url === "/api/models") {
      return { ok: true, status: 200, json: async () => payload, text: async () => JSON.stringify(payload) };
    }
    return { ok: false, status: 500, json: async () => ({}), text: async () => "" };
  };
  const xhr2 = [];
  w2.XMLHttpRequest = class {
    constructor() { this.upload = { addEventListener() {} }; this._listeners = {}; }
    open(m, u) { this._method = m; this._url = u; }
    addEventListener(ev, fn) { this._listeners[ev] = fn; }
    send(fd) { xhr2.push({ url: this._url, formData: fd }); }
  };
  w2.EventSource = class { constructor() {} close() {} addEventListener() {} };
  dom2.virtualConsole.on("jsdomError", () => {});

  w2.eval(appJs);
  const $2 = (id) => w2.document.getElementById(id);

  await wait(
    () => $2("whisperModel") && !$2("whisperModel").disabled && $2("whisperModel").options.length > 1,
    15000,
    "null-default catalogue load"
  );
  const sel = $2("whisperModel");
  check("no model is silently selected when effective_default is null",
    sel.value === "", `value='${sel.value}'`);
  check("a placeholder option is offered instead",
    [...sel.options].some((o) => o.value === "" && /Select a model/.test(o.textContent)),
    [...sel.options].map((o) => `${o.value}:${o.textContent}`).join(" | "));
  check("configuration error is surfaced to the user",
    /invalid/i.test($2("modelStatus").textContent), $2("modelStatus").textContent);

  const file2 = new w2.File([new Uint8Array(8)], "x.mp3", { type: "audio/mpeg" });
  Object.defineProperty($2("fileInput"), "files", { value: [file2], configurable: true });
  $2("fileInput").dispatchEvent(new w2.Event("change", { bubbles: true }));
  await wait(() => $2("fileName").textContent.length > 0, 5000, "file selected (null default)");
  $2("btnTranscribe").click();
  await new Promise((r) => setTimeout(r, 300));
  check("submission is blocked while no model is selected", xhr2.length === 0,
    `${xhr2.length} request(s)`);

  // An explicit valid pick unblocks submission.
  sel.value = "small";
  $2("btnTranscribe").click();
  await wait(() => xhr2.length > 0, 5000, "explicit selection submission");
  check("explicit valid selection submits the chosen id",
    xhr2[0] && xhr2[0].formData.get("whisper_model") === "small",
    String(xhr2[0] && xhr2[0].formData.get("whisper_model")));
  dom2.window.close();
}

async function checkIndependentInit() {
  console.log("\n-- init is not gated on the model catalogue (finding #6) --");
  const dom3 = new JSDOM(html, {
    url: BASE + "/",
    runScripts: "outside-only",
    pretendToBeVisual: true,
  });
  const w3 = dom3.window;
  const requested = [];
  let modelsResolve;
  const modelsPending = new Promise((res) => { modelsResolve = res; });
  const jsonResponse = (obj) => ({
    ok: true, status: 200, json: async () => obj, text: async () => JSON.stringify(obj),
  });
  const modelsPayload = {
    catalogue_version: 1,
    effective_default: "small",
    configuration_error: null,
    inventory: { status: "ok" },
    models: [{ id: "small", label: "small", present: true, aliases: [] }],
    defaults: {
      beam_size: 1, temperature: 0.0, chunk_length: 20, no_speech_threshold: 0.6,
      condition_on_prev: false, min_turn_duration: 1.2, min_silence: 0.7,
      min_cluster_size: 35, min_word_count: 3,
    },
  };
  // /api/models hangs until we release it; every other endpoint answers at once.
  w3.fetch = (url) => {
    requested.push(url);
    if (url === "/api/models") return modelsPending.then(() => jsonResponse(modelsPayload));
    if (url === "/api/status") return Promise.resolve(jsonResponse({}));
    if (url === "/api/groups") return Promise.resolve(jsonResponse([]));
    if (url === "/api/jobs") return Promise.resolve(jsonResponse([]));
    return Promise.resolve(jsonResponse({}));
  };
  w3.XMLHttpRequest = class {
    constructor() { this.upload = { addEventListener() {} }; }
    open() {}
    addEventListener() {}
    send() {}
  };
  w3.EventSource = class { constructor() {} close() {} addEventListener() {} };
  dom3.virtualConsole.on("jsdomError", () => {});

  let released = false;
  modelsResolve = ((orig) => () => { released = true; orig(); })(modelsResolve);

  w3.eval(appJs);
  // Let the independent (non-model) requests fire while /api/models is pending.
  await new Promise((r) => setTimeout(r, 200));
  check("status/groups/jobs initialize before the model catalogue resolves",
    !released &&
      requested.includes("/api/status") &&
      requested.includes("/api/groups") &&
      requested.includes("/api/jobs"),
    requested.join(","));

  modelsResolve();
  await new Promise((r) => setTimeout(r, 100));
  dom3.window.close();
}

async function main() {
  // --- 0. Model selector is driven by GET /api/models ---
  const modelSelect = $("whisperModel");
  await wait(
    () => modelSelect && !modelSelect.disabled && modelSelect.options.length > 1,
    15000,
    "model selector population"
  );
  const catalogue = await (await realFetch("/api/models")).json();
  const catalogueIds = catalogue.models.map((m) => m.id);
  const optionIds = [...modelSelect.options].map((o) => o.value).filter(Boolean);
  check("model select lists exactly the catalogue ids",
    JSON.stringify(optionIds) === JSON.stringify(catalogueIds),
    `ui=${optionIds.join(",")} api=${catalogueIds.join(",")}`);
  check("model select is enabled after the catalogue loads", modelSelect.disabled === false);
  check("effective default is selected",
    modelSelect.value === catalogue.effective_default,
    `value='${modelSelect.value}' default='${catalogue.effective_default}'`);
  check("availability suffix reflects unknown inventory",
    catalogue.models.every((m) => m.present !== null) ||
      [...modelSelect.options].some((o) => /availability unknown/.test(o.textContent)),
    [...modelSelect.options].map((o) => o.textContent).join(" | "));

  // Displayed == initialized == submitted for the numeric defaults.
  check("chunk length input initialized from the API default",
    $("advChunkLength").value === String(catalogue.defaults.chunk_length),
    `input='${$("advChunkLength").value}' api='${catalogue.defaults.chunk_length}'`);
  check("min cluster size input initialized from the API default",
    $("advMinClusterSize").value === String(catalogue.defaults.min_cluster_size),
    `input='${$("advMinClusterSize").value}' api='${catalogue.defaults.min_cluster_size}'`);

  // --- 1. Device selectors populate from the real /api/compute/devices ---
  const trans = $("computeTranscriptionDevice");
  const diar = $("computeDiarizationDevice");
  await wait(
    () => trans && trans.options.length >= 4,
    15000,
    "device selector population"
  );
  const values = [...trans.options].map((o) => o.value);
  check("transcription select offers 'Not selected'", values.includes(""));
  check("transcription select offers CPU", values.includes("cpu"));
  check("transcription select lists both GPUs", values.includes(GPU_3060) && values.includes(GPU_1050));
  const gpuOption = [...trans.options].find((o) => o.value === GPU_1050);
  check("GPU option label shows name + free VRAM",
    /1050 Ti/.test(gpuOption.textContent) && /free/.test(gpuOption.textContent),
    gpuOption.textContent);
  const diarValues = [...diar.options].map((o) => o.value);
  check("diarization select offers 'same'", diarValues.includes("same"));
  const advTrans = $("advTranscriptionDevice");
  check("advanced transcription override defaults to saved default (empty)",
    advTrans && advTrans.value === "", `value='${advTrans && advTrans.value}'`);

  // --- 2. Save defaults round-trips through the real settings API ---
  trans.value = GPU_1050;
  diar.value = "same";
  $("computeWhisperPrecision").value = "auto";
  $("computeSaveBtn").click();
  await wait(
    () => $("computeStatus") && $("computeStatus").textContent.startsWith("Saved."),
    10000,
    "save status"
  );
  const settings = await (await realFetch("/api/compute/settings")).json();
  check("saved default persisted to transcription role",
    settings.resolved && settings.resolved.id === GPU_1050,
    JSON.stringify(settings.resolved));
  check("saved diarization follows transcription",
    settings.settings.diarization.device.backend === "same_as_transcription");
  check("saved precision persisted",
    settings.settings.transcription.compute_type === "auto");
  const reloaded = await (await realFetch("/api/compute/settings")).json();
  check("resolved device name resolved", reloaded.resolved_device_name && /1050 Ti/.test(reloaded.resolved_device_name), reloaded.resolved_device_name);

  // --- 3. VRAM monitor shows the SELECTED device ---
  await wait(
    () => {
      const label = $("vramLabel");
      return label && /1050 Ti/.test(label.textContent);
    },
    15000,
    "selected-device VRAM label"
  );
  check("VRAM label names the selected device", true);
  const label = $("vramLabel");
  check("VRAM label shows used/total of that device",
    /\d/.test(label.textContent) && /\//.test(label.textContent), label.textContent);

  // --- 4. Test button wiring (probe will fail in sandbox: no worker interpreter) ---
  $("computeTestBtn").click();
  await wait(
    () => {
      const el = $("computeTestResult");
      return el && el.textContent && !el.textContent.startsWith("Running");
    },
    60000,
    "compute test result"
  );
  const testResult = $("computeTestResult").textContent;
  check("Test button produced a rendered result", testResult.length > 0, testResult.slice(0, 120));
  console.log("  (test result content: " + testResult.replace(/\n/g, " | ").slice(0, 200) + ")");

  // --- 5. Per-job override flows into the submission FormData ---
  const file = new window.File([new Uint8Array(64)], "interview.mp3", { type: "audio/mpeg" });
  Object.defineProperty($("fileInput"), "files", { value: [file], configurable: true });
  $("fileInput").dispatchEvent(new window.Event("change", { bubbles: true }));
  await wait(() => $("fileName") && $("fileName").textContent.length > 0, 5000, "file selected");
  check("file selection reflected in UI", /interview\.mp3/.test($("fileName").textContent));

  advTrans.value = GPU_3060; // per-job override differs from the saved default
  $("btnTranscribe").click();
  await wait(() => xhrCalls.length > 0, 10000, "submission XHR");
  const submission = xhrCalls.find((c) => c.url === "/api/transcribe");
  check("submission FormData built for /api/transcribe", Boolean(submission));
  const sentDevice = submission && submission.formData.get("transcription_device");
  check("per-job transcription override included in submission", sentDevice === GPU_3060, String(sentDevice));
  const sentModel = submission && submission.formData.get("whisper_model");
  check("submitted model equals the selected catalogue id",
    sentModel === modelSelect.value, `sent='${sentModel}' selected='${modelSelect.value}'`);
  check("diarization override empty when unset (saved default applies)",
    submission && !submission.formData.get("diarization_device"));

  // Wait for the (stubbed) response to be processed before lifecycle checks:
  // the success path consumes the file, hides the info bar, and leaves the
  // button disabled until a new file is picked.
  await wait(
    () => $("fileInfo").hidden === true && $("uploadProgressText").textContent.includes("Upload complete"),
    10000,
    "upload success handling"
  );
  check("successful upload consumes the file and disables transcribe",
    $("btnTranscribe").disabled);
  const file2 = new window.File([new Uint8Array(64)], "interview2.mp3", { type: "audio/mpeg" });
  Object.defineProperty($("fileInput"), "files", { value: [file2], configurable: true });
  $("fileInput").dispatchEvent(new window.Event("change", { bubbles: true }));
  await wait(() => !$("btnTranscribe").disabled, 5000, "button re-enabled on new file");
  check("selecting a new file re-enables the button", true);

  // --- 6. A CPU selection is valid: VRAM panel says so, not 'no valid device' ---
  trans.value = "cpu";
  $("computeSaveBtn").click();
  await wait(
    () => $("computeStatus") && $("computeStatus").textContent.startsWith("Saved."),
    10000,
    "cpu save status"
  );
  await wait(
    () => {
      const label = $("vramLabel");
      return label && /CPU selected/.test(label.textContent);
    },
    15000,
    "cpu VRAM label"
  );
  check("CPU selection shows 'CPU selected — no GPU VRAM'",
    /CPU selected/.test($("vramLabel").textContent), $("vramLabel").textContent);

  // --- 7. Null effective_default: nothing selected, submission blocked ---
  await checkNullDefaultScenario();

  // --- 8. Page init is not gated on the model catalogue ---
  await checkIndependentInit();

  // --- report ---
  if (failures.length) {
    console.error(`\n${failures.length} FAILURE(S):`);
    failures.forEach((f) => console.error("  - " + f));
    process.exit(1);
  }
  console.log("\nAll UI behavioral checks passed.");
  process.exit(0);
}

main().catch((e) => {
  console.error("UI test error:", e.message);
  process.exit(1);
});
