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

// Validate the one local, erased declaration before checking its symbol.
function checkRecord(ts, alias, request) {
  const type = request.args.find(([key]) => key === request.state.parameter)[1];
  requireProfile(ts.isTypeAliasDeclaration(alias) && alias.name.text === type &&
    !alias.modifiers && !alias.typeParameters && ts.isTypeLiteralNode(alias.type));
  const fields = request.state.fields;
  requireProfile(alias.type.members.length === fields.length);
  for (const [i, member] of alias.type.members.entries()) {
    requireProfile(ts.isPropertySignature(member) && ts.isIdentifier(member.name) &&
      !member.questionToken && !member.modifiers && member.name.text === fields[i][0] &&
      member.type?.kind === (fields[i][1] === "number" ? ts.SyntaxKind.NumberKeyword : ts.SyntaxKind.BooleanKeyword));
  }
}

function checkStateSymbol(ts, checker, file, fn, state) {
  const p = fn.parameters.find(param => param.name.text === state.parameter);
  const alias = file.statements[0];
  requireProfile(ts.isTypeReferenceNode(p.type) && ts.isIdentifier(p.type.typeName) &&
    checker.getSymbolAtLocation(p.type.typeName) === checker.getSymbolAtLocation(alias.name));
  const fields = checker.getPropertiesOfType(checker.getTypeAtLocation(p));
  requireProfile(fields.length === state.fields.length && fields.every((field,i) =>
    field.name === state.fields[i][0] && field.declarations?.length === 1 &&
    field.valueDeclaration === alias.type.members[i] &&
    checker.typeToString(checker.getTypeAtLocation(field.valueDeclaration)) === state.fields[i][1]));
}

// Keep direct record mutation separate from the scalar expression grammar.
// Only a state parameter may receive a replacement record. Passing or using
// that parameter as a scalar (including coercion) remains unsupported.
function stateSyntax(ts, file, state, visit) {
  const names = state.fields.map(([key]) => key);
  const receiver = n => ts.isIdentifier(n) && n.text === state.parameter;
  const field = n => ts.isPropertyAccessExpression(n) && !n.questionDotToken &&
    receiver(n.expression) && names.includes(n.name.text);

  function literal(node, descriptor) {
    requireProfile(ts.isObjectLiteralExpression(node));
    const seen = new Set();
    for (const prop of node.properties) {
      requireProfile(prop.name && ts.isIdentifier(prop.name) && !seen.has(prop.name.text));
      const key = prop.name.text;
      seen.add(key);
      if (descriptor && key === "get") {
        requireProfile(ts.isMethodDeclaration(prop) && !prop.modifiers && !prop.asteriskToken &&
          !prop.parameters.length && !prop.typeParameters && prop.body?.statements.length === 1 &&
          ts.isThrowStatement(prop.body.statements[0]));
        // Admit only a closed throwing trap, including before type erasure.
        const trap = prop.body.statements[0].expression;
        requireProfile(!prop.type && ts.isNewExpression(trap) &&
          ts.isIdentifier(trap.expression) && trap.expression.text === "Error" &&
          trap.arguments?.length === 1 && ts.isStringLiteral(trap.arguments[0]));
        visit(trap);
      } else {
        requireProfile(ts.isPropertyAssignment(prop) && (descriptor ?
          ["value","configurable","writable","enumerable"].includes(key) : names.includes(key)));
        if (descriptor && key === "value" &&
            (prop.initializer.kind === ts.SyntaxKind.NullKeyword ||
             (ts.isIdentifier(prop.initializer) && prop.initializer.text === "undefined"))) continue;
        visit(prop.initializer);
      }
    }
    requireProfile(descriptor || seen.size === names.length);
  }

  function mutation(expr) {
    if (ts.isBinaryExpression(expr) && expr.operatorToken.kind === ts.SyntaxKind.EqualsToken) {
      if (receiver(expr.left)) return literal(expr.right,false);
      requireProfile(field(expr.left));
      return visit(expr.right);
    }
    requireProfile(ts.isCallExpression(expr) && !expr.typeArguments && !expr.questionDotToken);
    const [record,key,descriptor] = expr.arguments;
    const op = expr.expression.getText(file);
    requireProfile(record && receiver(record) && key);
    if (op === "Reflect.deleteProperty") {
      return requireProfile(expr.arguments.length === 2 && ts.isStringLiteral(key));
    }
    if (op === "Object.setPrototypeOf") {
      return requireProfile(expr.arguments.length === 2 && key.kind === ts.SyntaxKind.NullKeyword);
    }
    requireProfile(op === "Object.defineProperty" && expr.arguments.length === 3 &&
      (ts.isStringLiteral(key) || (ts.isCallExpression(key) && !key.questionDotToken &&
        !key.typeArguments && !key.arguments.length && ts.isIdentifier(key.expression) &&
        key.expression.text === "Symbol")));
    literal(descriptor,true);
  }
  return {receiver,field,mutation};
}

function checkLeaf(ts, file, request, js = false) {
  requireProfile(!file.parseDiagnostics.length);
  const hasAlias = request.state && !js;
  requireProfile(file.statements.length === (hasAlias ? 2 : 1) && !file.referencedFiles.length &&
    !file.typeReferenceDirectives.length && !file.libReferenceDirectives.length &&
    !file.hasNoDefaultLib && !/@ts-(ignore|nocheck|expect-error)/i.test(file.text));
  if (hasAlias) checkRecord(ts, file.statements[0], request);
  const fn = file.statements[hasAlias ? 1 : 0];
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
  const record = request.state && stateSyntax(ts, file, request.state, visit);
  if (record) {
    // With no imports, locals or other top-level values, only these
    // bindings could shadow a standard-library operation.
    for (const global of ["Object","Reflect","Symbol","undefined"])
      requireProfile(!params.has(global) && fn.name.text !== global);
  }
  function visit(node) {
    if (record) {
      if (ts.isExpressionStatement(node)) return record.mutation(node.expression);
      if (record.field(node)) return;
      requireProfile(!record.receiver(node));
    }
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
  if (request.state) checkStateSymbol(ts, checker, file, fn, request.state);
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
