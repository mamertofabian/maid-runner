"use strict";
// Private, one-shot bridge. It never imports the target or writes into the build.
const fs = require("node:fs");
const path = require("node:path");
const crypto = require("node:crypto");
const root = process.cwd();
const lib = path.join(root, "node_modules/typescript/lib");

function requireProfile(ok) {
  if (!ok) throw new RangeError("unsupported");
}

// A syntactic leaf profile, not a control-flow or purity analysis. Only a
// direct export, primitive parameters and context-independent expressions.
function checkLeaf(ts, file, request, js = false) {
  requireProfile(!file.parseDiagnostics.length);
  requireProfile(file.statements.length === 1 && !file.referencedFiles.length &&
    !file.typeReferenceDirectives.length && !file.libReferenceDirectives.length &&
    !file.hasNoDefaultLib && !/@ts-(ignore|nocheck|expect-error)/i.test(file.text));
  const fn = file.statements[0];
  requireProfile(ts.isFunctionDeclaration(fn) && fn.body && !fn.asteriskToken &&
    !fn.typeParameters && fn.name?.text === request.name &&
    fn.modifiers?.length === 1 && fn.modifiers[0].kind === ts.SyntaxKind.ExportKeyword &&
    fn.parameters.length === request.args.length && (js ? !fn.type : fn.type?.getText(file) === request.result));
  const params = new Set();
  for (const [i, p] of fn.parameters.entries()) {
    requireProfile(ts.isIdentifier(p.name) && p.name.text !== "this" && !p.questionToken && !p.dotDotDotToken &&
      !p.initializer && !p.modifiers && p.name.text === request.args[i][0] &&
      (js ? !p.type : p.type?.getText(file) === request.args[i][1]));
    params.add(p.name.text);
  }
  const allowed = new Set([
    "Block", "ReturnStatement", "IfStatement", "ThrowStatement",
    "ParenthesizedExpression", "ConditionalExpression", "BinaryExpression",
    "PrefixUnaryExpression", "NumericLiteral", "TrueKeyword", "FalseKeyword",
    "StringLiteral", "QuestionToken", "ColonToken",
  ].map(k => ts.SyntaxKind[k]));
  function visit(node) {
    if (ts.isIdentifier(node)) return requireProfile(params.has(node.text));
    if (ts.isCallExpression(node) || ts.isNewExpression(node)) {
      const callee = node.expression;
      const name = callee.getText(file);
      const known = ts.isNewExpression(node) ? name === "Error" :
        ["Math.max", "Math.min", "Math.abs", "Math.floor", "Math.ceil", "Math.round", "String", "Error"].includes(name);
      requireProfile(known && !node.typeArguments && !params.has(name.split(".")[0]) &&
        fn.name.text !== name.split(".")[0]);
      for (const arg of node.arguments ?? []) visit(arg);
      return;
    }
    requireProfile(allowed.has(node.kind));
    if (ts.isBinaryExpression(node)) {
      requireProfile(["+", "-", "*", "/", "%", "**", "===", "!==", "<", ">", "<=", ">=", "&&", "||"].includes(node.operatorToken.getText(file)));
      visit(node.left);
      visit(node.right);
      return;
    }
    if (ts.isPrefixUnaryExpression(node))
      requireProfile([ts.SyntaxKind.PlusToken, ts.SyntaxKind.MinusToken, ts.SyntaxKind.ExclamationToken].includes(node.operator));
    ts.forEachChild(node, visit);
  }
  visit(fn.body);
  return fn;
}

function compile(request) {
  const project = require("node:module").createRequire(path.join(root, "package.json"));
  requireProfile(project.resolve("typescript") === path.join(lib, "typescript.js"));
  const ts = project("typescript");
  requireProfile(ts.version === project("typescript/package.json").version);
  const src = path.resolve(root, request.path);
  const text = fs.readFileSync(src, "utf8");
  const syntax = ts.createSourceFile(src, text, ts.ScriptTarget.Latest, true);
  checkLeaf(ts, syntax, request);
  const config = ts.getParsedCommandLineOfConfigFile(path.join(root,"tsconfig.json"), {}, {
    ...ts.sys, onUnRecoverableConfigFileDiagnostic() { throw new Error(); },
  });
  requireProfile(config && !config.errors.length && config.fileNames.length === 1 &&
    config.fileNames[0] === src && config.options.module === ts.ModuleKind.NodeNext &&
    config.options.moduleResolution === ts.ModuleResolutionKind.NodeNext);
  const program = ts.createProgram(config.fileNames, config.options);
  for (const source of program.getSourceFiles()) {
    requireProfile(source.fileName === src || (path.dirname(source.fileName) === lib &&
      /^lib[.\w-]*\.d\.ts$/.test(path.basename(source.fileName))));
  }
  const file = program.getSourceFile(src);
  requireProfile(file && file.text === text && file.impliedNodeFormat === ts.ModuleKind.ESNext);
  const fn = checkLeaf(ts, file, request);
  const checker = program.getTypeChecker();
  const symbol = checker.getExportsOfModule(checker.getSymbolAtLocation(file));
  requireProfile(symbol.length === 1 && symbol[0].valueDeclaration === fn &&
    symbol[0].declarations.length === 1);
  const signature = checker.getSignatureFromDeclaration(fn);
  requireProfile(signature && !signature.thisParameter &&
    signature.parameters.length === request.args.length &&
    signature.parameters.every((p, i) => p.getName() === request.args[i][0]));
  if (ts.getPreEmitDiagnostics(program).length) throw new Error();
  for (const item of [...fn.parameters, fn]) {
    const type = item === fn ? checker.getReturnTypeOfSignature(signature) :
      checker.getTypeAtLocation(item);
    requireProfile(checker.typeToString(type) === item.type.getText(file));
  }
  let emitted;
  const build = program.emit(undefined, (name, bytes) => {
    requireProfile(name === src.slice(0,-3) + ".js" && emitted === undefined);
    emitted = bytes;
  });
  requireProfile(!build.emitSkipped && !build.diagnostics.length && emitted);
  const isolated = ts.transpileModule(text, { fileName: src.slice(0, -3) + ".mts",
    compilerOptions: config.options, reportDiagnostics: true });
  requireProfile(!isolated.diagnostics.length && isolated.outputText === emitted &&
    Buffer.byteLength(emitted) <= 131072);
  // Matching builds can still introduce helpers or imports.
  checkLeaf(ts, ts.createSourceFile("output.js", emitted, ts.ScriptTarget.Latest, true,
    ts.ScriptKind.JS), request, true);
  return { runtime: process.version, compiler: ts.version, emitted,
    source: "sha256:" + crypto.createHash("sha256").update(text).digest("hex") };
}

try {
  const request = JSON.parse(fs.readFileSync(process.argv[2],"utf8"));
  fs.writeFileSync(process.argv[3], JSON.stringify(compile(request)), {flag:"wx"});
} catch (error) {
  process.exitCode = error instanceof RangeError ? 42 : 1;
}
