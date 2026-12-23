"use strict";
// Trusted code only. Each ESM instance gets fresh intrinsics and globals.
// Threads own short batches so V8 can release their entire module graphs.
const { Worker, isMainThread, workerData, parentPort, resourceLimits } = require("node:worker_threads");
const { createHash } = require("node:crypto");
const vm = require("node:vm");
const fs = require("node:fs");
const BATCH = 512;
const RSS_LIMIT = 1536 * 1024 * 1024;
const HEAP_MB = 224;

function check(condition) {
  if (!condition) throw new Error("invalid semantic batch");
}
function scalar(value, type) {
  if (type === "boolean") {
    check(typeof value === "boolean");
    return ["b", value];
  }
  check(type === "number" && Number.isSafeInteger(value) && !Object.is(value, -0));
  return ["i", String(value)];
}
function decode(wire, type) {
  check(Array.isArray(wire) && wire.length === 2);
  if (type === "boolean") {
    check(wire[0] === "b" && typeof wire[1] === "boolean");
    return wire[1];
  }
  check(type === "number" && wire[0] === "i" && typeof wire[1] === "string" &&
    /^(0|-?[1-9][0-9]{0,15})$/.test(wire[1]));
  const value = Number(wire[1]);
  const [tag, canonical] = scalar(value, type);
  check(wire[0] === tag && wire[1] === canonical);
  return value;
}
function budget() {
  check(process.memoryUsage.rss() < RSS_LIMIT);
}
async function execute({source, name, params, result, rows, start}) {
  check(resourceLimits.maxOldGenerationSizeMb === HEAP_MB);
  const values = [];
  for (const row of rows) {
    budget();
    check(Array.isArray(row) && row.length === 2 && row[0] === start + values.length);
    const [id, args] = row;
    check(Array.isArray(args) && args.length === params.length);
    const inputs = args.map((v,i) => decode(v, params[i]));
    const context = vm.createContext(undefined, {codeGeneration: {strings:false, wasm:false}});
    const module = new vm.SourceTextModule(source, {context});
    await module.link(() => { throw new Error("imports unavailable"); });
    await module.evaluate();
    const fn = module.namespace[name];
    check(typeof fn === "function" && fn.length === params.length);
    const observed = fn(...inputs);
    values.push([id, scalar(observed, result)]);
  }
  parentPort.postMessage(values);
}

function batch(data) {
  return new Promise((resolve,reject) => {
    const worker = new Worker(__filename, {
      workerData:data,
      resourceLimits:{maxOldGenerationSizeMb:HEAP_MB,maxYoungGenerationSizeMb:16}
    });
    let reply;
    worker.on("message", message => {
      check(!reply && Array.isArray(message) && message.length === data.rows.length);
      reply=message;
    });
    worker.on("error",reject);
    worker.once("exit", code => code === 0 && reply ? resolve(reply) : reject(new Error()));
  });
}
async function main() {
  const [input,output,mode] = process.argv.slice(2);
  if (typeof vm.SourceTextModule !== "function") process.exit(42);
  const watchdog = setInterval(budget,25);
  watchdog.unref();
  if (mode === undefined) return respond(input, output);
  check(mode === "reduce");
  // The supervisor enforces the shared deadline. Requests arrive serially.
  for (let count = 0; ; count++) {
    while (!fs.existsSync(input)) {
      if (fs.existsSync(input + ".stop")) return;
      await new Promise(resolve => setTimeout(resolve, 2));
    }
    check(count < 1000);
    await respond(input, output + ".part");
    fs.unlinkSync(input);
    fs.renameSync(output + ".part", output);
  }
}

async function respond(input, output) {
  budget();
  check(fs.statSync(input).size <= 40 * 1024 * 1024);
  const raw = fs.readFileSync(input);
  const packet = JSON.parse(raw.toString("utf8"));
  // Canonical serialization also rejects duplicate keys and trailing records.
  check(raw.equals(Buffer.from(JSON.stringify(packet))) && Object.keys(packet).length === 10);
  const {version,nonce,digest,count,rows,source,emit,name,params,result} = packet;
  check(typeof nonce === "string" && typeof digest === "string");
  check(version === 1 && /^[a-f0-9]{32}$/.test(nonce) && /^sha256:[a-f0-9]{64}$/.test(digest));
  check(typeof source === "string" && Buffer.byteLength(source) <= 131072 &&
    emit === "sha256:"+createHash("sha256").update(source).digest("hex"));
  check(Array.isArray(rows) && count === rows.length && count > 0 && count <= 65536);
  check(typeof name === "string" && Array.isArray(params) && params.length <= 16 &&
    [...params,result].every(t => t === "number" || t === "boolean"));
  let next=0;
  const replies=[];
  async function slot() {
    while (next < count) {
      const start=next;
      next+=BATCH;
      replies[start/BATCH]=await batch({source,name,params,result,start,rows:rows.slice(start,start+BATCH)});
    }
  }
  await Promise.all(Array.from({length:Math.min(8,Math.ceil(count/BATCH))},slot));
  budget();
  const response = JSON.stringify({version,nonce,digest,count,rows:replies.flat()});
  check(Buffer.byteLength(response) <= 4 * 1024 * 1024);
  fs.writeFileSync(output,response,{flag:"wx",mode:0o600});
}

(isMainThread ? main() : execute(workerData)).catch(() => process.exit(1));
