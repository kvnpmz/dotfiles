"use strict";
// Panel check, run with: node stager/e2e/harness.js   (uses ports 5196, 5197, 5198)
// Runs the real panel.html script in a fake page with a fake Goose host, against the real
// stager extension (server.py) and the real speech layer code on test ports (fake ASR/LLM).
const { spawn } = require("child_process");
const fs = require("fs");
const path = require("path");
const readline = require("readline");
const vm = require("vm");

const E2E = __dirname;
const LAYER = "http://127.0.0.1:5196";
const CLIP = path.join(E2E, "clipboard.txt");
const BUSY = ["Rewriting", "Undoing", "Clearing", "Copying", "Saving", "rewriting"];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let failures = 0;
let layerProc = null;
let mcp = null;

function check(name, ok, got) {
  console.log((ok ? "PASS " : "FAIL ") + name + (ok ? "" : "\n     got: " + JSON.stringify(got)));
  if (!ok) failures += 1;
}

async function waitFor(fn, ms = 4000) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    try { if (await fn()) return true; } catch (e) { /* not yet */ }
    await sleep(40);
  }
  return false;
}

// -- the speech layer under test --------------------------------------------
function startLayer() {
  layerProc = spawn("python3", [path.join(E2E, "layer.py")], {
    env: { ...process.env, SPEECH_LAYER_PORT: "5196", STAGER_E2E_KEY: "x" },
    stdio: ["ignore", "ignore", "inherit"],
  });
}
async function layerState() { return (await fetch(LAYER + "/stage")).json(); }
async function dictate(text) {
  const fd = new FormData();
  fd.append("file", new Blob([text]), "audio.wav");
  fd.append("model", "whisper-1");
  fd.append("response_format", "json");
  fd.append("language", "en");
  const r = await fetch(LAYER + "/v1/audio/transcriptions", { method: "POST", body: fd });
  return (await r.json()).text;
}

// -- the stager extension over stdio, the way Goose runs it ------------------
function startMcp() {
  const proc = spawn("python3", [path.join(E2E, "mcp_server.py")], {
    env: { ...process.env, STAGER_LAYER_URL: LAYER, PATH: path.join(E2E, "bin") + ":" + process.env.PATH },
    stdio: ["pipe", "pipe", "inherit"],
  });
  const waiting = new Map();
  let nextId = 1;
  readline.createInterface({ input: proc.stdout }).on("line", (line) => {
    const m = JSON.parse(line);
    const w = waiting.get(m.id);
    if (w) { waiting.delete(m.id); w(m); }
  });
  return {
    proc,
    call(method, params) {
      const id = nextId++;
      proc.stdin.write(JSON.stringify({ jsonrpc: "2.0", id, method, params: params || {} }) + "\n");
      return new Promise((resolve) => waiting.set(id, resolve));
    },
  };
}

// -- fake Goose host: answers what the panel posts ---------------------------
const host = {
  holdNextState: false,
  held: null,
  toolCalls: [],
  async fromPanel(panel, msg) {
    if (msg.method === "ui/initialize") {
      panel.deliver({ jsonrpc: "2.0", id: msg.id, result: {
        protocolVersion: "2025-11-21", hostInfo: { name: "fake-goose", version: "0" },
        hostCapabilities: {}, hostContext: {} } });
    } else if (msg.method === "ui/notifications/initialized") {
      panel.initialized = true;
    } else if (msg.method === "ui/notifications/size-changed") {
      panel.heights.push(msg.params.height);
    } else if (msg.method === "tools/call") {
      this.toolCalls.push(msg.params.name);
      const r = await mcp.call("tools/call", msg.params);
      const reply = r.error ? { jsonrpc: "2.0", id: msg.id, error: r.error }
                            : { jsonrpc: "2.0", id: msg.id, result: r.result };
      if (msg.params.name === "stage_state" && this.holdNextState) {
        this.holdNextState = false;
        this.held = () => panel.deliver(reply);
        return;
      }
      panel.deliver(reply);
    }
  },
};

// -- the panel's own script in a fake page -----------------------------------
function openPanel(html, name) {
  const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
  const els = {};
  for (const id of ["chip", "capture", "draft", "rewrite", "undo", "clear", "copy", "status"]) {
    els[id] = {
      id, className: "", textContent: "", disabled: false, readOnly: false, value: "",
      selectionStart: 0, selectionEnd: 0, scrollHeight: 100, scrollTop: 0, clientHeight: 100,
      handlers: {},
      addEventListener(type, fn) { (this.handlers[type] = this.handlers[type] || []).push(fn); },
      fire(type) { (this.handlers[type] || []).forEach((fn) => fn({ type, target: this })); },
    };
  }
  const listeners = [];
  const panel = {
    name, els, heights: [], initialized: false, firstMethod: null,
    deliver(msg) { setImmediate(() => listeners.forEach((fn) => fn({ data: msg }))); },
    type(text) {
      const d = els.draft;
      if (d.readOnly) throw new Error(name + ": the text box is read-only");
      d.value += text;
      d.selectionStart = d.selectionEnd = d.value.length;
      d.fire("input");
    },
  };
  const window = {
    parent: { postMessage(msg) { panel.firstMethod = panel.firstMethod || msg.method; host.fromPanel(panel, msg); } },
    addEventListener(type, fn) { if (type === "message") listeners.push(fn); },
  };
  const document = {
    getElementById: (id) => els[id],
    activeElement: null,
    body: { getBoundingClientRect: () => ({ height: 1500 }) },
  };
  vm.runInContext(script, vm.createContext({ window, document, setTimeout, clearTimeout, console }));
  return panel;
}

async function press(panel, id) {
  const ok = await waitFor(() => !panel.els[id].disabled && !BUSY.includes(panel.els.chip.textContent));
  if (!ok) throw new Error(`${panel.name}: ${id} never became clickable`);
  panel.els[id].fire("click");
}

async function main() {
  const P1 = "I want the login page to remember my email address.";
  const P2 = "And make the sign in button bigger on mobile.";
  const TYPED = " Also fix the typo in the footer.";
  const P3 = "Then run the whole test suite.";
  const P4 = "Please keep the old colors.";
  const P5 = "This one should go to the chat box.";

  for (const f of ["stage.json", "clipboard.txt", "log.jsonl", "server.log"]) fs.rmSync(path.join(E2E, f), { force: true });
  startLayer();
  check("test layer starts", await waitFor(async () => (await fetch(LAYER + "/health")).ok, 8000));
  mcp = startMcp();
  const init = await mcp.call("initialize", { protocolVersion: "2025-06-18" });
  check("extension initializes", init.result && init.result.serverInfo.name === "prompt_stager", init);

  // The model calls stage_open; Goose then reads the panel resource and shows it.
  const opened = (await mcp.call("tools/call", { name: "stage_open", arguments: {} })).result;
  check("stage_open points Goose at the panel", opened._meta.ui.resourceUri === "ui://prompt-stager/panel", opened);
  const html = (await mcp.call("resources/read", { uri: "ui://prompt-stager/panel" })).result.contents[0].text;
  const A = openPanel(html, "A");

  check("panel initializes first, then polls",
    (await waitFor(() => A.initialized && host.toolCalls.includes("stage_state"))) && A.firstMethod === "ui/initialize",
    A.firstMethod);
  check("panel height is clamped to 1200", A.heights.includes(1200), A.heights);
  check("chip shows Capturing", await waitFor(() => A.els.chip.textContent === "Capturing"), A.els.chip.textContent);
  check("empty draft: Rewrite, Copy and Undo are off",
    A.els.rewrite.disabled && A.els.copy.disabled && A.els.undo.disabled);

  // 1. Dictation lands in the panel instead of the chat box.
  check("dictation returns nothing to the chat box", (await dictate(P1)) === "" && (await dictate(P2)) === "");
  const two = P1 + " " + P2;
  check("pieces appear in the panel", await waitFor(() => A.els.draft.value === two), A.els.draft.value);
  check("word count shows", A.els.status.textContent === "19 words", A.els.status.textContent);
  const calls = await (await fetch("http://127.0.0.1:5198/")).json();
  check("the draft is the context for the next piece", calls.length === 2 && calls[1].user.includes(P1), calls);

  // 2. Typing while talking: both survive.
  A.type(TYPED);
  check("dictating while typing still returns nothing", (await dictate(P3)) === "");
  const talked = two + TYPED + " " + P3;
  check("typed words and the piece said meanwhile both survive",
    await waitFor(async () => A.els.draft.value === talked && (await layerState()).draft === talked),
    [A.els.draft.value, (await layerState()).draft]);

  // 3. Rewrite, with a piece said while it runs.
  await press(A, "rewrite");
  check("busy while rewriting: chip says so, box is read-only",
    A.els.chip.textContent === "Rewriting" && A.els.draft.readOnly, [A.els.chip.textContent, A.els.draft.readOnly]);
  const polls = () => host.toolCalls.filter((n) => n === "stage_state").length;
  const pollsBefore = polls();
  check("dictation during the rewrite is captured", (await dictate(P4)) === "");
  await sleep(1100);
  check("polls keep going while the rewrite runs, still busy and read-only",
    polls() > pollsBefore && A.els.chip.textContent === "rewriting" && A.els.draft.readOnly,
    [polls() - pollsBefore, A.els.chip.textContent, A.els.draft.readOnly]);
  const rewritten = "Rewritten: " + talked + " " + P4;
  check("rewrite result plus the piece said meanwhile", await waitFor(() => A.els.draft.value === rewritten, 6000),
    A.els.draft.value);
  check("after the rewrite: Undo on, box editable", !A.els.undo.disabled && !A.els.draft.readOnly);
  await press(A, "undo");
  const undone = talked + " " + P4;
  check("Undo brings back the draft and keeps the later piece", await waitFor(() => A.els.draft.value === undone),
    A.els.draft.value);

  // 4. Copy pauses capture; dictation goes back to the chat box.
  await press(A, "copy");
  check("Copy puts the draft on the clipboard",
    await waitFor(() => fs.existsSync(CLIP) && fs.readFileSync(CLIP, "utf8") === undone),
    fs.existsSync(CLIP) && fs.readFileSync(CLIP, "utf8"));
  check("after Copy: chip Paused and a note",
    await waitFor(() => A.els.chip.textContent === "Paused" && A.els.status.textContent.startsWith("Copied.")),
    [A.els.chip.textContent, A.els.status.textContent]);
  check("after Copy dictation goes to the chat box", (await dictate(P5)) === P5);
  check("and the draft is unchanged", (await layerState()).draft === undone);

  // 5. New prompt clears and captures again; Undo brings the old one back.
  await press(A, "clear");
  check("New prompt empties the box and captures",
    await waitFor(() => A.els.draft.value === "" && A.els.chip.textContent === "Capturing"),
    [A.els.draft.value, A.els.chip.textContent]);
  await press(A, "undo");
  check("Undo after New prompt restores it", await waitFor(() => A.els.draft.value === undone), A.els.draft.value);

  // 6. A poll that was out while New prompt ran must not bring the old text back.
  host.holdNextState = true;
  await waitFor(() => host.held !== null);
  await press(A, "clear");
  await waitFor(() => A.els.draft.value === "");
  host.held();
  host.held = null;
  await sleep(200);
  check("a late poll does not bring back old text", A.els.draft.value === "", A.els.draft.value);
  await press(A, "undo");
  await waitFor(() => A.els.draft.value === undone);

  // 7. Capture toggle.
  await press(A, "capture");
  check("Pause capture", await waitFor(() => A.els.chip.textContent === "Paused" && A.els.capture.textContent === "Capture"),
    [A.els.chip.textContent, A.els.capture.textContent]);
  check("paused: dictation goes to the chat box", (await dictate(P5)) === P5);
  await press(A, "capture");
  check("Capture again", await waitFor(() => A.els.chip.textContent === "Capturing"), A.els.chip.textContent);

  // 8. Two panels: an edit made in one while the other's rewrite runs is kept.
  const B = openPanel(html, "B");
  check("a second panel shows the same draft", await waitFor(() => B.els.draft.value === undone), B.els.draft.value);
  await press(A, "rewrite");
  B.type(" Plus one more thing.");
  const bText = B.els.draft.value;
  await sleep(1100);  // B's save went out at 0.7 s and was refused
  const mid = await layerState();
  check("B keeps its typing while A's rewrite runs", mid.busy === "rewriting" && B.els.draft.value === bText,
    [mid.busy, B.els.draft.value]);
  check("B explains why it is waiting", B.els.status.textContent.startsWith("Wait for the rewrite"),
    B.els.status.textContent);
  check("B's edit is saved once the rewrite is done",
    await waitFor(async () => (await layerState()).draft === bText, 6000), (await layerState()).draft);
  check("and A shows it", await waitFor(() => A.els.draft.value === bText), A.els.draft.value);

  // 9. The layer goes away and comes back.
  layerProc.kill();
  check("layer down: chip Offline, status in red",
    await waitFor(() => A.els.chip.textContent === "Offline" && A.els.status.className.includes("bad")),
    [A.els.chip.textContent, A.els.status.textContent]);
  startLayer();
  check("layer back: draft kept, capturing again",
    await waitFor(() => A.els.chip.textContent === "Capturing" && A.els.draft.value === bText, 8000),
    [A.els.chip.textContent, A.els.draft.value]);

  // 10. A rewrite that fails says so in red and leaves the draft alone.
  A.type(" FAILME");
  const failText = A.els.draft.value;
  await waitFor(async () => (await layerState()).draft === failText);
  await press(A, "rewrite");
  check("a failed rewrite shows a red note",
    await waitFor(() => A.els.status.textContent.startsWith("Rewrite failed") && A.els.status.className.includes("bad"), 6000),
    [A.els.status.textContent, A.els.status.className]);
  check("and the draft is unchanged", A.els.draft.value === failText && (await layerState()).draft === failText,
    A.els.draft.value);

  // 11. The extension log has the actions but not the polls.
  const slog = fs.readFileSync(path.join(E2E, "server.log"), "utf8");
  check("extension log skips polls", slog.includes("CALL stage_rewrite") && !slog.includes("stage_state"), slog);

  console.log(failures ? `${failures} FAILED` : "ALL PASSED");
}

function stop(code) {
  try { layerProc.kill(); } catch (e) { /* gone */ }
  try { mcp.proc.kill(); } catch (e) { /* gone */ }
  for (const f of ["stage.json", "stage.json.tmp", "clipboard.txt", "log.jsonl", "server.log"]) {
    fs.rmSync(path.join(E2E, f), { force: true });
  }
  process.exit(code);
}
setTimeout(() => { console.log("TIMEOUT"); stop(3); }, 120000);
main().then(() => stop(failures ? 1 : 0), (e) => { console.log("CRASH", e); stop(2); });
