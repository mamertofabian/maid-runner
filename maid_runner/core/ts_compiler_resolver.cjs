"use strict";

const fs = require("fs");
const moduleApi = require("module");
const path = require("path");
const readline = require("readline");

const SOURCE_EXTENSIONS = [
  ".tsx",
  ".ts",
  ".jsx",
  ".js",
  ".mjs",
  ".cjs",
  ".mts",
  ".cts",
];

const IMPORT_RESOLUTION_PROJECT_CACHE = new Map();

function main() {
  const raw = fs.readFileSync(0, "utf8");
  const request = JSON.parse(raw);
  const projectRoot = path.resolve(String(request.projectRoot || "."));
  const compilerRoot = request.command === "resolveImportFile"
    ? path.resolve(String(request.compilerRoot || projectRoot))
    : projectRoot;
  if (!isInsideOrEqual(projectRoot, compilerRoot)) {
    return null;
  }
  const ts = loadTypescript(compilerRoot);

  if (request.command === "resolveImportFile") {
    if (ts === null) {
      return { status: "unavailable" };
    }
    const resolved = resolveImportFile(ts, projectRoot, compilerRoot, request);
    return resolved === null
      ? { status: "unresolved" }
      : { status: "resolved", path: resolved };
  }

  if (request.command === "checkReturnContracts") {
    return checkReturnContracts(ts, projectRoot, request);
  }

  if (ts === null) {
    if (request.command === "resolveMany") {
      return Array.isArray(request.requests)
        ? request.requests.map(() => null)
        : [];
    }
    return null;
  }

  if (request.command === "resolveMany") {
    return resolveMany(ts, projectRoot, request);
  }
  const results = resolveMany(ts, projectRoot, { requests: [request] });
  return results.length > 0 ? results[0] : null;
}

function resolveMany(ts, projectRoot, request) {
  const requests = Array.isArray(request.requests) ? request.requests : [];
  return requests.map((item) => {
    if (!item || typeof item !== "object") {
      return null;
    }

    const itemProjectRoot = path.resolve(String(item.projectRoot || projectRoot));
    const itemTs = itemProjectRoot === projectRoot ? ts : loadTypescript(itemProjectRoot);
    if (itemTs === null) {
      return null;
    }

    if (item.command === "resolveImport") {
      return resolveImport(itemTs, itemProjectRoot, item);
    }
    if (item.command === "resolveReexport") {
      return resolveReexport(itemTs, itemProjectRoot, item);
    }
    return null;
  });
}

function respondToSessionLine(line) {
  const request = JSON.parse(line);
  const projectRoot = path.resolve(String(request.projectRoot || "."));
  const ts = loadTypescript(projectRoot);

  if (request.command === "checkReturnContracts") {
    return checkReturnContracts(ts, projectRoot, request);
  }

  if (ts === null) {
    if (request.command === "resolveMany") {
      return Array.isArray(request.requests)
        ? request.requests.map(() => null)
        : [];
    }
    return null;
  }

  if (request.command === "resolveImport") {
    return resolveImport(ts, projectRoot, request);
  }
  if (request.command === "resolveReexport") {
    return resolveReexport(ts, projectRoot, request);
  }
  if (request.command === "resolveMany") {
    return resolveMany(ts, projectRoot, request);
  }
  return null;
}

function checkReturnContracts(ts, projectRoot, request) {
  const crypto = require("crypto");
  const source = typeof request.source === "string" ? request.source : "";
  const hash = crypto.createHash("sha256").update(source, "utf8").digest("hex");
  const expectations = Array.isArray(request.expectations) ? request.expectations : [];
  const requestHash = crypto.createHash("sha256").update(JSON.stringify([
    hash, path.resolve(projectRoot, String(request.sourcePath || ".")),
    path.resolve(projectRoot, String(request.configPath || ".")),
    expectations.map(item => [item.name, item.line, item.expectedType]),
  ]), "utf8").digest("hex");
  const result = {
    sourceSha256: hash,
    requestSha256: requestHash,
    compilerVersion: ts ? ts.version : null,
    configPath: null,
    strictNullChecks: null,
    items: expectations.map(item => ({
      name: item.name, line: item.line, status: "unavailable",
      inferredType: null, diagnostics: ["Compiler return proof unavailable"],
    })),
  };
  const fail = message => {
    result.items.forEach(item => { item.diagnostics = [message]; });
    return result;
  };
  if (request.requestSha256 !== undefined && request.requestSha256 !== requestHash) {
    return fail("Request fingerprint mismatch");
  }
  if (!ts) return fail("Local TypeScript SDK is unavailable");
  if (typeof request.source !== "string" || request.sourceSha256 !== hash) {
    return fail("Invalid supplied source or source hash mismatch");
  }
  if (!request.configPath || !request.sourcePath) return fail("Explicit source and owning config are required");
  const configPath = path.resolve(projectRoot, request.configPath);
  const sourcePath = path.resolve(projectRoot, request.sourcePath);
  result.configPath = configPath;
  const config = ts.readConfigFile(configPath, ts.sys.readFile);
  const diagnosticText = diagnostic => ts.flattenDiagnosticMessageText(diagnostic.messageText, "\n");
  if (config.error) return fail(diagnosticText(config.error));
  const parsed = ts.parseJsonConfigFileContent(config.config, ts.sys, path.dirname(configPath), undefined, configPath);
  if (parsed.errors.length) return fail(parsed.errors.map(diagnosticText).join("\n"));
  if (!programIncludesFile(ts, parsed, sourcePath)) {
    return fail("Source file is not included in the explicitly supplied owning config");
  }
  if (!/\.(?:ts|tsx|mts|cts)$/.test(sourcePath)) return fail("Return proofs require a TypeScript source file");
  if (parsed.options.noCheck) return fail("Compiler noCheck disables semantic proof checking");
  // Library-check flags are performance shortcuts, not return-type semantics.
  // Disable them so diagnostics cannot skip the requested target file.
  const options = { ...parsed.options, noEmit: true, skipLibCheck: false, skipDefaultLibCheck: false };
  result.strictNullChecks = options.strictNullChecks === undefined ? !!options.strict : !!options.strictNullChecks;
  const kind = sourcePath.endsWith(".tsx") ? ts.ScriptKind.TSX : ts.ScriptKind.TS;
  const original = ts.createSourceFile(sourcePath, source, ts.ScriptTarget.Latest, true, kind);
  if (original.isDeclarationFile) return fail("Declaration files are unsupported for implementation-return proofs");
  if (original.checkJsDirective && !original.checkJsDirective.enabled) {
    return fail("Source @ts-nocheck disables semantic proof checking");
  }
  if (original.parseDiagnostics.length) return fail(original.parseDiagnostics.map(diagnosticText).join("\n"));
  const declarations = original.statements.filter(ts.isFunctionDeclaration);
  const aliases = [];
  const eligible = [];
  let overlay = source + "\n;\n";
  expectations.forEach((expectation, index) => {
    const item = result.items[index];
    const reject = message => { item.diagnostics = [message]; };
    if (typeof expectation.name !== "string" || !Number.isInteger(expectation.line) || expectation.line < 1 || typeof expectation.expectedType !== "string" || !expectation.expectedType.trim()) {
      reject("Invalid declaration identity or expected type"); return;
    }
    const candidates = declarations.filter(node => node.name && node.name.text === expectation.name);
    if (candidates.length !== 1 || !candidates[0].body || candidates[0].type ||
        original.getLineAndCharacterOfPosition(candidates[0].getStart(original)).line + 1 !== expectation.line) {
      reject("Expected one unannotated top-level function declaration at the requested line; overloads are unsupported"); return;
    }
    const scanner = ts.createScanner(ts.ScriptTarget.Latest, false, ts.LanguageVariant.Standard, expectation.expectedType);
    let token;
    let suppressed = false;
    while ((token = scanner.scan()) !== ts.SyntaxKind.EndOfFileToken) {
      if ((token === ts.SyntaxKind.SingleLineCommentTrivia || token === ts.SyntaxKind.MultiLineCommentTrivia) &&
          /@ts-(?:ignore|expect-error|nocheck|check)\b/.test(scanner.getTokenText())) {
        suppressed = true;
      }
    }
    if (suppressed) { reject("Expected type cannot contain checking directives"); return; }
    // Parse the expression alone before placing it in the owning module scope.
    const probe = ts.createSourceFile("expected.ts", "type __expected = " + expectation.expectedType + ";", ts.ScriptTarget.Latest, true);
    if (probe.parseDiagnostics.length || probe.statements.length !== 1 || !ts.isTypeAliasDeclaration(probe.statements[0])) {
      reject("Expected type must be one inert valid type expression"); return;
    }
    let alias = "__maid_return_" + hash + "_" + index;
    while (source.includes(alias)) alias += "_";
    aliases[index] = alias;
    eligible.push(index);
    // Export only for existing external modules; preserve global-script semantics.
    overlay += "\n" + (ts.isExternalModule(original) ? "export " : "") + "type " + alias + " = " + expectation.expectedType + ";\n";
  });
  if (!eligible.length) return result;
  const host = ts.createCompilerHost(options, true);
  const getSourceFile = host.getSourceFile.bind(host);
  host.getSourceFile = (name, ...args) => path.resolve(name) === sourcePath
    ? ts.createSourceFile(sourcePath, overlay, ts.ScriptTarget.Latest, true, kind)
    : getSourceFile(name, ...args);
  const program = ts.createProgram(parsed.fileNames, options, host);
  const target = program.getSourceFile(sourcePath);
  if (!target) return fail("Supplied source is unavailable in the compiler program");
  const diagnostics = [
    ...program.getOptionsDiagnostics(),
    ...program.getSyntacticDiagnostics(target),
    ...program.getSemanticDiagnostics(target),
  ];
  if (diagnostics.length) return fail(diagnostics.map(diagnosticText).join("\n"));
  const checker = program.getTypeChecker();
  const functions = target.statements.filter(ts.isFunctionDeclaration);
  const typeAliases = target.statements.filter(ts.isTypeAliasDeclaration);
  eligible.forEach(index => {
    const item = result.items[index];
    const declaration = functions.find(node => node.name && node.name.text === item.name);
    const alias = typeAliases.find(node => node.name.text === aliases[index]);
    const signature = checker.getSignatureFromDeclaration(declaration);
    if (!signature || !alias) { item.diagnostics = ["Compiler could not identify return type"]; return; }
    const actual = checker.getReturnTypeOfSignature(signature);
    const expected = checker.getTypeFromTypeNode(alias.type);
    if ((actual.flags | expected.flags) & (ts.TypeFlags.Any | ts.TypeFlags.Unknown)) {
      item.diagnostics = ["Top-level any, unknown, or error types cannot establish a return contract"]; return;
    }
    item.inferredType = checker.typeToString(actual);
    item.status = checker.isTypeAssignableTo(actual, expected) && checker.isTypeAssignableTo(expected, actual)
      ? "matched" : "mismatched";
    item.diagnostics = [];
  });
  return result;
}

function loadTypescript(projectRoot) {
  const packageJson = findPackageJson(projectRoot) || path.join(projectRoot, "package.json");

  try {
    const projectRequire = moduleApi.createRequire(packageJson);
    return projectRequire("typescript");
  } catch (_error) {
    // Fall through to the bridge environment for MAID Runner's own tests.
  }

  try {
    return require("typescript");
  } catch (_error) {
    return null;
  }
}

function findPackageJson(projectRoot) {
  let current = projectRoot;
  while (true) {
    const candidate = path.join(current, "package.json");
    if (fs.existsSync(candidate)) {
      return candidate;
    }
    const parent = path.dirname(current);
    if (parent === current) {
      return null;
    }
    current = parent;
  }
}

function loadProject(ts, projectRoot, extraRootName) {
  const projectConfig = readProjectConfig(ts, projectRoot);
  const options = projectConfig.options;
  let rootNames = projectConfig.rootNames;

  if (projectConfig.configError) {
    return { options, host: ts.createCompilerHost(options, true), program: null };
  }

  if (extraRootName && !rootNames.includes(extraRootName)) {
    rootNames = rootNames.concat([extraRootName]);
  }

  const host = ts.createCompilerHost(options, true);
  const program = ts.createProgram(rootNames, options, host);
  return { options, host, program };
}

function loadImportResolutionProject(ts, projectRoot, importerFile) {
  const cacheKey = importResolutionProjectCacheKey(ts, projectRoot, importerFile);
  const cached = IMPORT_RESOLUTION_PROJECT_CACHE.get(cacheKey);
  if (cached) {
    return cached;
  }

  const projectConfig = readProjectConfig(ts, projectRoot);
  const project = {
    options: projectConfig.options,
    host: ts.createCompilerHost(projectConfig.options, true),
  };
  IMPORT_RESOLUTION_PROJECT_CACHE.set(cacheKey, project);
  return project;
}

function readProjectConfig(ts, projectRoot) {
  const configPath = ts.findConfigFile(projectRoot, ts.sys.fileExists, "tsconfig.json");
  const defaultOptions = {
    allowJs: true,
    jsx: ts.JsxEmit.ReactJSX,
    moduleResolution: ts.ModuleResolutionKind.Node10,
  };

  if (!configPath) {
    return {
      configPath: null,
      options: defaultOptions,
      rootNames: [],
      configError: false,
    };
  }

  const configFile = ts.readConfigFile(configPath, ts.sys.readFile);
  if (configFile.error) {
    return {
      configPath,
      options: defaultOptions,
      rootNames: [],
      configError: true,
    };
  }

  const parsed = ts.parseJsonConfigFileContent(
    configFile.config,
    ts.sys,
    path.dirname(configPath),
    undefined,
    configPath
  );
  return {
    configPath,
    options: parsed.options,
    rootNames: parsed.fileNames,
    configError: false,
  };
}

function importResolutionProjectCacheKey(ts, projectRoot, importerFile) {
  const configPath = ts.findConfigFile(projectRoot, ts.sys.fileExists, "tsconfig.json");
  return JSON.stringify([
    path.resolve(projectRoot),
    configPath ? path.resolve(configPath) : "",
    configPath ? projectConfigSignature(ts, projectRoot, configPath) : "no-config",
    importerResolutionSignature(projectRoot, importerFile),
  ]);
}

function projectConfigSignature(ts, projectRoot, configPath) {
  const visited = new Set();
  const signatures = [];

  function visit(candidate) {
    const resolved = path.resolve(candidate);
    if (visited.has(resolved)) {
      return;
    }
    visited.add(resolved);
    signatures.push(fileContentSignature(resolved));

    const configFile = ts.readConfigFile(resolved, ts.sys.readFile);
    if (configFile.error || !configFile.config || !configFile.config.extends) {
      return;
    }

    const extendedConfigs = Array.isArray(configFile.config.extends)
      ? configFile.config.extends
      : [configFile.config.extends];
    for (const extendedConfig of extendedConfigs) {
      if (typeof extendedConfig !== "string" || extendedConfig.length === 0) {
        continue;
      }
      const extendedPath = resolveExtendsPath(projectRoot, resolved, extendedConfig);
      if (extendedPath) {
        visit(extendedPath);
      } else {
        signatures.push(`unresolved-extends:${extendedConfig}`);
      }
    }
  }

  visit(configPath);
  return signatures.join("|");
}

function resolveExtendsPath(projectRoot, configPath, extendedConfig) {
  if (extendedConfig.startsWith(".") || path.isAbsolute(extendedConfig)) {
    const candidate = path.resolve(path.dirname(configPath), extendedConfig);
    return withJsonExtension(candidate);
  }

  try {
    const configRequire = moduleApi.createRequire(configPath);
    return configRequire.resolve(extendedConfig);
  } catch (_error) {
    return null;
  }
}

function withJsonExtension(candidate) {
  if (fs.existsSync(candidate)) {
    return candidate;
  }
  if (path.extname(candidate) === "") {
    const jsonCandidate = `${candidate}.json`;
    if (fs.existsSync(jsonCandidate)) {
      return jsonCandidate;
    }
  }
  return candidate;
}

function importerResolutionSignature(projectRoot, importerFile) {
  const importerPath = path.resolve(projectRoot, importerFile);
  const packageJson = nearestPackageJson(projectRoot, path.dirname(importerPath));
  return JSON.stringify([
    path.relative(path.resolve(projectRoot), path.dirname(importerPath)),
    packageJson ? fileContentSignature(packageJson) : "no-package-json",
  ]);
}

function nearestPackageJson(projectRoot, startDir) {
  const absoluteRoot = path.resolve(projectRoot);
  let current = path.resolve(startDir);
  while (isInsideOrEqual(absoluteRoot, current)) {
    const candidate = path.join(current, "package.json");
    if (fs.existsSync(candidate)) {
      return candidate;
    }
    const parent = path.dirname(current);
    if (parent === current) {
      break;
    }
    current = parent;
  }
  return null;
}

function fileContentSignature(fileName) {
  try {
    return `${path.resolve(fileName)}:${fs.readFileSync(fileName, "utf8")}`;
  } catch (_error) {
    return `${path.resolve(fileName)}:<missing>`;
  }
}

function resolveImport(ts, projectRoot, request) {
  const specifier = String(request.specifier || "");
  const importerModule = String(request.importerModule || "");
  if (!specifier || !importerModule) {
    return null;
  }

  const importerFile = moduleFileCandidate(projectRoot, importerModule);
  const project = loadImportResolutionProject(ts, projectRoot, importerFile);
  const resolved = ts.resolveModuleName(
    specifier,
    importerFile,
    project.options,
    project.host
  ).resolvedModule;

  if (!resolved || !resolved.resolvedFileName) {
    return null;
  }

  return moduleIdFromFile(projectRoot, resolved.resolvedFileName, {
    collapseIndex: !specifierTargetsIndex(specifier),
  });
}

function resolveImportFile(ts, projectRoot, compilerRoot, request) {
  const specifier = String(request.specifier || "");
  const importerFile = path.resolve(projectRoot, String(request.importerFile || ""));
  if (
    !specifier ||
    !isInsideProject(path.relative(projectRoot, importerFile)) ||
    typeof ts.getModeForUsageLocation !== "function" ||
    typeof ts.getImpliedNodeFormatForFile !== "function"
  ) {
    return null;
  }
  const configPath = path.join(compilerRoot, "tsconfig.json");
  let options = {
    allowJs: true,
    jsx: ts.JsxEmit.ReactJSX,
    moduleResolution: ts.ModuleResolutionKind.Node10,
  };
  if (fs.existsSync(configPath)) {
    options = owningImportOptions(ts, projectRoot, configPath, importerFile);
    if (options === null) {
      return null;
    }
  }
  const source = ts.createSourceFile(
    importerFile,
    `import {} from ${JSON.stringify(specifier)};`,
    ts.ScriptTarget.Latest,
    true
  );
  source.impliedNodeFormat = ts.getImpliedNodeFormatForFile(
    importerFile, undefined, ts.sys, options
  );
  const mode = ts.getModeForUsageLocation(
    source, source.statements[0].moduleSpecifier, options
  );
  const resolved = ts.resolveModuleName(
    specifier, importerFile, options, ts.sys, undefined, undefined, mode
  ).resolvedModule;
  if (!resolved || !resolved.resolvedFileName) {
    return null;
  }
  const realFile = realpathOrSelf(path.resolve(resolved.resolvedFileName));
  const relative = path.relative(projectRoot, realFile);
  if (!isInsideProject(relative) || hasPathSegment(relative, "node_modules")) {
    return null;
  }
  return toPosix(relative);
}

function owningImportOptions(ts, projectRoot, configPath, importerFile) {
  if (typeof ts.resolveProjectReferencePath !== "function") {
    return null;
  }
  const visited = new Set();
  const active = new Set();
  const owners = [];
  let invalid = false;

  function visit(candidate) {
    const configFile = realpathOrSelf(path.resolve(candidate));
    if (
      !isInsideProject(path.relative(projectRoot, configFile)) ||
      hasPathSegment(path.relative(projectRoot, configFile), "node_modules") ||
      active.has(configFile)
    ) {
      invalid = true;
      return;
    }
    if (visited.has(configFile)) {
      return;
    }
    visited.add(configFile);
    active.add(configFile);
    const config = ts.readConfigFile(configFile, ts.sys.readFile);
    if (config.error) {
      invalid = true;
      active.delete(configFile);
      return;
    }
    const parsed = ts.parseJsonConfigFileContent(
      config.config, ts.sys, path.dirname(configFile), undefined, configFile
    );
    if (parsed.errors.length > 0) {
      invalid = true;
      active.delete(configFile);
      return;
    }
    if (programIncludesFile(ts, parsed, importerFile)) {
      owners.push(parsed.options);
    }
    for (const reference of parsed.projectReferences || []) {
      visit(ts.resolveProjectReferencePath(reference));
    }
    active.delete(configFile);
  }

  visit(configPath);
  return !invalid && owners.length === 1 ? owners[0] : null;
}

function programIncludesFile(ts, parsed, fileName) {
  if (parsed.fileNames.some(name => path.resolve(name) === fileName)) {
    return true;
  }
  if (parsed.fileNames.length === 0) {
    return false;
  }
  const program = ts.createProgram({
    rootNames: parsed.fileNames,
    options: parsed.options,
    projectReferences: parsed.projectReferences,
  });
  return program.getSourceFile(fileName) !== undefined;
}

function resolveReexport(ts, projectRoot, request) {
  const moduleId = String(request.module || "");
  const name = String(request.name || "");
  if (!moduleId || !name) {
    return null;
  }

  const moduleFile = existingModuleFile(projectRoot, moduleId);
  if (moduleFile === null) {
    return null;
  }

  const project = loadProject(ts, projectRoot, moduleFile);
  if (project.program === null) {
    return null;
  }

  const sourceFile = project.program.getSourceFile(moduleFile);
  if (!sourceFile) {
    return null;
  }

  const checker = project.program.getTypeChecker();
  const moduleSymbol = sourceFile.symbol || checker.getSymbolAtLocation(sourceFile);
  if (!moduleSymbol) {
    return null;
  }

  const exported = checker
    .getExportsOfModule(moduleSymbol)
    .find((symbol) => symbol.getName() === name);
  if (!exported || hasNamespaceExportDeclaration(ts, exported)) {
    return null;
  }

  const target = isAlias(ts, exported) ? checker.getAliasedSymbol(exported) : exported;
  if (!target) {
    return null;
  }

  const declaration = declarationForResolvedSymbol(target, sourceFile);
  if (!declaration) {
    return null;
  }
  if (declaration.getSourceFile().fileName === sourceFile.fileName) {
    return null;
  }

  const resolvedModule = moduleIdFromFile(
    projectRoot,
    declaration.getSourceFile().fileName,
    { collapseIndex: false }
  );
  if (resolvedModule === null) {
    return null;
  }

  return {
    module: resolvedModule,
    name: symbolName(target, declaration, name),
  };
}

function moduleFileCandidate(projectRoot, moduleId) {
  const base = path.resolve(projectRoot, moduleId);
  for (const extension of SOURCE_EXTENSIONS) {
    const candidate = `${base}${extension}`;
    if (fs.existsSync(candidate)) {
      return candidate;
    }
  }
  return `${base}.ts`;
}

function existingModuleFile(projectRoot, moduleId) {
  const base = path.resolve(projectRoot, moduleId);
  for (const extension of SOURCE_EXTENSIONS) {
    const candidate = `${base}${extension}`;
    if (fs.existsSync(candidate)) {
      return candidate;
    }
  }
  for (const extension of SOURCE_EXTENSIONS) {
    const candidate = path.join(base, `index${extension}`);
    if (fs.existsSync(candidate)) {
      return candidate;
    }
  }
  return null;
}

function moduleIdFromFile(projectRoot, fileName, options) {
  const absoluteRoot = path.resolve(projectRoot);
  const absoluteFile = path.resolve(fileName);
  const originalRelative = path.relative(absoluteRoot, absoluteFile);
  const originalInside = isInsideProject(originalRelative);
  const originalInNodeModules = hasPathSegment(originalRelative, "node_modules");

  let selected = null;
  const realFile = realpathOrSelf(absoluteFile);
  const realRelative = path.relative(absoluteRoot, realFile);
  if (isInsideProject(realRelative) && !hasPathSegment(realRelative, "node_modules")) {
    selected = realFile;
  } else if (originalInside && !originalInNodeModules) {
    selected = absoluteFile;
  }

  if (selected === null) {
    return null;
  }

  let relative = path.relative(absoluteRoot, selected);
  relative = stripSourceExtension(relative);

  if (options.collapseIndex && path.basename(relative) === "index") {
    relative = path.dirname(relative);
  }

  return toPosix(relative);
}

function stripSourceExtension(value) {
  for (const extension of SOURCE_EXTENSIONS) {
    if (value.endsWith(extension)) {
      return value.slice(0, -extension.length);
    }
  }
  return value;
}

function specifierTargetsIndex(specifier) {
  const trimmed = specifier.replace(/\/+$/, "");
  const base = trimmed.slice(trimmed.lastIndexOf("/") + 1);
  return stripSourceExtension(base) === "index";
}

function isInsideProject(relativePath) {
  return (
    relativePath !== "" &&
    !relativePath.startsWith("..") &&
    !path.isAbsolute(relativePath)
  );
}

function isInsideOrEqual(root, candidate) {
  return root === candidate || isInsideProject(path.relative(root, candidate));
}

function hasPathSegment(value, segment) {
  return value.split(path.sep).includes(segment);
}

function realpathOrSelf(fileName) {
  try {
    return fs.realpathSync(fileName);
  } catch (_error) {
    return fileName;
  }
}

function isAlias(ts, symbol) {
  return (symbol.flags & ts.SymbolFlags.Alias) !== 0;
}

function hasNamespaceExportDeclaration(ts, symbol) {
  return (symbol.declarations || []).some(
    (declaration) => declaration.kind === ts.SyntaxKind.NamespaceExport
  );
}

function declarationForResolvedSymbol(symbol, barrelSourceFile) {
  const declarations = symbol.declarations || [];
  return (
    declarations.find(
      (declaration) => declaration.getSourceFile().fileName !== barrelSourceFile.fileName
    ) ||
    declarations.find((declaration) => declaration.getSourceFile().fileName)
  );
}

function symbolName(symbol, declaration, requestedName) {
  if (declaration.name && typeof declaration.name.getText === "function") {
    const declaredName = declaration.name.getText();
    if (declaredName && declaredName !== "default") {
      return declaredName;
    }
  }

  const name = symbol.getName();
  if (name && name !== "default" && name !== "__export") {
    return name;
  }
  return requestedName;
}

function toPosix(value) {
  return value.split(path.sep).join("/");
}

// Impact resolution is isolated from the live resolver and its session.
// All application reads, including negative probes, use this virtual host.
function snapshotHost(ts, entries) {
  const root = "/snapshot";
  const files = new Map();
  const directories = new Map();
  const normalize = name => path.posix.resolve(root, name);
  function dir(key) {
    if (!directories.has(key)) directories.set(key, { files: [], directories: [] });
    return directories.get(key);
  }
  dir(root);
  for (const [name, text] of entries) {
    const key = normalize(name);
    requireImpact(key === root + "/" + name && !files.has(key));
    files.set(key, text);
    let parent = path.posix.dirname(key);
    dir(parent).files.push(path.posix.basename(key));
    while (parent !== root) {
      const next = path.posix.dirname(parent);
      const children = dir(next).directories;
      const child = path.posix.basename(parent);
      if (children.includes(child)) break;
      children.push(child);
      parent = next;
    }
  }
  const host = {
    fileExists: n => files.has(normalize(n)),
    readFile: n => files.get(normalize(n)),
    directoryExists: n => directories.has(normalize(n)),
    getDirectories: n => directories.get(normalize(n))?.directories || [],
    realpath: normalize,
    getCurrentDirectory: () => root,
    getCanonicalFileName: normalize,
    useCaseSensitiveFileNames: true,
    readDirectory: (n, exts, exclude, include, depth) => ts.matchFiles(
      n, exts, exclude, include, true, root, depth,
      name => directories.get(normalize(name)) || { files: [], directories: [] }, normalize
    )
  };
  return { root, host, files };
}

function requireImpact(ok) {
  if (!ok) throw new Error("incomplete impact");
}

function checkSelectors(data) {
  // Custom exclusions can undo TypeScript's implicit package exclusions.
  requireImpact(!Object.hasOwn(data,"exclude"));
  for (const key of ["files","include"]) {
    if (!Object.hasOwn(data,key)) continue;
    requireImpact(Array.isArray(data[key]));
    for (const selector of data[key]) {
      requireImpact(typeof selector === "string" && selector.length &&
        !selector.startsWith("/") && !/[\\:]/.test(selector));
      const parts = selector.replace(/^\.\//,"").split("/");
      // A leading star in e.g. *.venv can consume zero characters.
      // Accept literal components and only the native recursive TS glob.
      if (key === "include" && parts.at(-1) === "*.ts") {
        parts.pop();
        if (parts.at(-1) === "**") parts.pop();
      }
      requireImpact(parts.every(part => part && !part.startsWith(".") &&
        !/[?*]/.test(part) && !["venv","__pycache__","node_modules"].includes(part.toLowerCase())));
    }
  }
}

function projectPath(root, base, relative) {
  requireImpact(typeof relative === "string" && relative && !/[\\:#%?]/.test(relative) &&
    !relative.startsWith("/") && !relative.split("/").some(s =>
      ["node_modules","venv","__pycache__"].includes(s.toLowerCase()) ||
      (s.startsWith(".") && s !== "." && s !== "..")));
  const pathParts = path.posix.relative(root,base).split("/").filter(Boolean);
  for (const part of relative.split("/")) {
    if (part === "..") requireImpact(pathParts.pop());
    else if (part && part !== ".") pathParts.push(part);
  }
  return path.posix.join(root,...pathParts);
}

function impactPackages(tree) {
  const {root,files}=tree;
  const top = JSON.parse(files.get(root+"/package.json"));
  const workspace = top.workspaces ?? [];
  requireImpact(Array.isArray(workspace));
  const dirs = new Set([root]);
  for (const pattern of workspace) {
    requireImpact(typeof pattern === "string" && !pattern.includes("*"));
    const dir = projectPath(root,root,pattern);
    requireImpact(!dirs.has(dir) && files.has(dir+"/package.json"));
    dirs.add(dir);
  }
  const packages = new Map();
  for (const [file,text] of files) {
    if (!file.endsWith("/package.json")) continue;
    const pkg=JSON.parse(text);
    const dir=path.dirname(file);
    requireImpact(dirs.has(dir) && pkg.type==="module" && !pkg.imports &&
      !pkg.browser && !pkg.scripts && (dir===root || !pkg.workspaces));
    for(const key of ["types","typings","main","module","typesVersions","imports","browser","bin"])
      requireImpact(!Object.hasOwn(pkg,key));
    if (pkg.name !== undefined) {
      requireImpact(typeof pkg.name==="string" && pkg.name!=="vitest" && !packages.has(pkg.name));
      packages.set(pkg.name,{pkg,dir});
    } else requireImpact(dir === root && !pkg.exports);
    if (pkg.exports !== undefined) {
      requireImpact(pkg.exports && typeof pkg.exports==="object" && !Array.isArray(pkg.exports));
      for (const [subpath, choices] of Object.entries(pkg.exports)) {
        // Only exact keys and whole trailing component wildcards have
        // matching specificity in both the TS and Node resolution models.
        requireImpact(subpath==="." || /^\.\/(?:[a-zA-Z0-9_-]+\/)*(?:[a-zA-Z0-9_-]+|\*)$/.test(subpath));
        if (choices === null) continue;
        const targets = typeof choices==="string" ? [choices] : Object.values(choices);
        if (typeof choices!=="string") {
          // Node chooses the first matching condition even when that file
          // is absent. The compiler can instead continue to the next one.
          requireImpact(Object.keys(choices).every(c=>["default","import","require"].includes(c)) &&
            Object.hasOwn(choices,"import") !== Object.hasOwn(choices,"default"));
        }
        for (const target of targets) {
          requireImpact(typeof target==="string" && target.startsWith("./") && target.endsWith(".ts") &&
            !target.split("/").includes(".."));
          requireImpact(!target.includes("*") || (subpath.endsWith("/*") &&
            target.split("*").length === 2 && target.endsWith("/*.ts")));
          projectPath(root,dir,target);
        }
      }
    }
  }
  tree.packages=packages;
  tree.vitest=top.devDependencies?.vitest==="4.1.7";
}

function impactOptions(ts, tree, sources) {
  const {root,host,files}=tree;
  impactPackages(tree);
  const allowed = new Set(["target","module","moduleResolution","strict","types","noEmit",
    "skipLibCheck","allowImportingTsExtensions","esModuleInterop","verbatimModuleSyntax",
    "baseUrl","paths","composite"]);
  const owners=new Map(), projects=new Map(), active=new Set(), configs=new Set();
  function read(filename, parents) {
    requireImpact(files.has(filename) && !parents.has(filename) && parents.size<16);
    parents.add(filename);
    configs.add(filename);
    const dir=path.dirname(filename);
    const config=ts.readJsonConfigFile(filename,host.readFile);
    requireImpact(!config.parseDiagnostics.length);
    const data=ts.convertToObject(config,[]);
    // TypeScript expands path templates before normalizing selectors. The
    // virtual root must not turn an external target into a local candidate.
    requireImpact(!JSON.stringify(data).includes("${"));
    requireImpact(Object.keys(data).every(k=>["compilerOptions","files","include","extends","references"].includes(k)));
    checkSelectors(data);
    const opts=data.compilerOptions ?? {};
    requireImpact(Object.keys(opts).every(k=>allowed.has(k)));
    // Check the original spelling before TypeScript normalizes it against
    // the synthetic host root. Never mistake /snapshot for the real project.
    if (Object.hasOwn(opts,"baseUrl")) projectPath(root,dir,opts.baseUrl);
    if (Object.hasOwn(data,"references")) {
      requireImpact(Array.isArray(data.references));
      for (const ref of data.references) {
        requireImpact(Object.keys(ref).length===1);
        projectPath(root,dir,ref.path);
      }
    }
    if (Object.hasOwn(data,"extends")) {
      requireImpact(typeof data.extends==="string" && /^\.{1,2}\//.test(data.extends));
      const base=projectPath(root,dir,data.extends);
      requireImpact(host.fileExists(base));
      requireImpact(/\.jsonc?$/.test(base));
      read(base, parents);
    }
    return config;
  }
  function visit(filename) {
    requireImpact(!active.has(filename));
    if (projects.has(filename)) return;
    active.add(filename);
    const dir=path.dirname(filename);
    const config=read(filename,new Set());
    const parsed=ts.parseJsonSourceFileConfigFileContent(config,host,dir,undefined,filename);
    requireImpact(!parsed.errors.length);
    const refs=new Set();
    for (const ref of parsed.projectReferences || []) {
      const target=ts.resolveProjectReferencePath(ref);
      requireImpact(target.startsWith(root+"/") && !refs.has(target));
      refs.add(target);
      visit(target);
      requireImpact(projects.get(target).opts.composite && !projects.get(target).opts.noEmit);
    }
    const opts=parsed.options;
    const project={opts,refs,filename};
    projects.set(filename,project);
    if (parsed.fileNames.length) {
      requireImpact(((opts.module===ts.ModuleKind.NodeNext && opts.moduleResolution===ts.ModuleResolutionKind.NodeNext) ||
        (opts.module===ts.ModuleKind.ESNext && opts.moduleResolution===ts.ModuleResolutionKind.Bundler)) &&
        Array.isArray(opts.types) && !opts.types.length && opts.target>=ts.ScriptTarget.ES2022);
      const base=opts.baseUrl || opts.pathsBasePath || dir;
      requireImpact(base===root || base.startsWith(root+"/"));
      // A wildcard must preserve whole components on both sides. A
      // partial match can synthesize an otherwise excluded directory.
      function whole(name) {
        requireImpact(typeof name === "string" && (!name.includes("*") ||
          name === "*" || (name.endsWith("/*") && !name.slice(0,-1).includes("*"))));
      }
      for (const [pattern,values] of Object.entries(opts.paths || {})) {
        requireImpact(Array.isArray(values));
        whole(pattern);
        for(const target of values) {
          whole(target);
          projectPath(root,base,target);
        }
      }
      for(const name of parsed.fileNames) {
        requireImpact(!owners.has(name) && files.has(name));
        owners.set(name,project);
      }
    } else requireImpact(refs.size);
    active.delete(filename);
  }
  visit(root+"/tsconfig.json");
  for(const name of files.keys())
    if(name.endsWith("/tsconfig.json")) requireImpact(configs.has(name));
  requireImpact(owners.size===sources.length && sources.every(n=>owners.has(n)));
  tree.owners=owners;
  return new Map(Array.from(owners,([name,p])=>[name,p.opts]));
}

function impactTarget(ts,tree,src,stmt,opts) {
  const literal=stmt.moduleSpecifier;
  const spec=literal.text, name=src.fileName;
  const relative=/^\.{1,2}\//.test(spec);
  // Vite virtual modules take precedence over package self-exports.
  if (tree.vitest) requireImpact(!/^(?:@vite|@vitest|vite)(?:\/|$)/.test(spec) &&
    !spec.startsWith("vitest/"));
  if (relative) projectPath(tree.root,path.dirname(name),spec);
  else {
    // Validate substitutions before the compiler can normalize away a
    // parent step or reinterpret an alias as an absolute path.
    requireImpact(!moduleApi.isBuiltin(spec) && spec.split("/").every(part =>
      /^[a-zA-Z0-9_@-][a-zA-Z0-9_@.-]*$/.test(part) &&
      !["venv","__pycache__","node_modules"].includes(part.toLowerCase())));
  }
  const mode=ts.getModeForUsageLocation(src,literal,opts);
  const resolve=options=>ts.resolveModuleName(spec,name,options,tree.host,undefined,undefined,mode).resolvedModule;
  const binding=resolve(opts);
  if (spec==="vitest") {
    const clause=stmt.importClause, names=clause?.namedBindings;
    requireImpact(tree.vitest && !binding && /\.(?:test|spec)\.ts$/.test(name) &&
      !clause?.name && names && ts.isNamedImports(names) &&
      names.elements.every(e=>["test","it","expect","describe"].includes((e.propertyName||e.name).text)));
    return null;
  }
  requireImpact(binding && tree.owners.has(binding.resolvedFileName));
  const to=binding.resolvedFileName, owner=tree.owners.get(name), provider=tree.owners.get(to);
  requireImpact(owner===provider || owner.refs.has(provider.filename));
  if (relative) {
    // A directory's types entry can differ from its executable entry.
    // Narrow only for direct files, including the ESM .js -> .ts mapping.
    if (tree.vitest) requireImpact(/\.(ts|js)$/.test(spec));
    const file=projectPath(tree.root,path.dirname(name),spec);
    const direct=file.endsWith(".js") ? file.slice(0,-3)+".ts" :
      file.endsWith(".ts") ? file : file+".ts";
    requireImpact(direct===to);
  } else {
    const packageName=spec.split("/").slice(0,spec.startsWith("@")?2:1).join("/");
    const entry=tree.packages.get(packageName);
    if(owner !== provider) requireImpact(entry);
    if (entry && !name.startsWith(entry.dir+"/")) {
      requireImpact(!tree.vitest && spec===packageName &&
        path.resolve(entry.dir,entry.pkg.exports["."])===to);
    }
    if (tree.vitest || (entry && name.startsWith(entry.dir+"/"))) {
      // An alias is not evidence that a runner will load the same bytes.
      const native=resolve({...opts,paths:undefined,baseUrl:undefined});
      requireImpact(entry && native?.resolvedFileName===to);
    } else requireImpact(opts.paths || opts.baseUrl);
  }
  return binding;
}

function impactModule(ts, tree, name, options) {
  const text = tree.files.get(name);
  const src = ts.createSourceFile(name, text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TS);
  src.impliedNodeFormat = ts.getImpliedNodeFormatForFile(name, undefined, tree.host, options);
  requireImpact(!src.isDeclarationFile && !src.parseDiagnostics.length && ts.isExternalModule(src) &&
    (src.impliedNodeFormat === ts.ModuleKind.ESNext || options.moduleResolution===ts.ModuleResolutionKind.Bundler) && !src.referencedFiles.length &&
    !src.typeReferenceDirectives.length && !src.libReferenceDirectives.length &&
    !src.hasNoDefaultLib && !/@(?:vitest|jest)-environment/i.test(text) && !/@jsx/i.test(text) && !/@ts-(ignore|nocheck|expect-error)/i.test(text));
  function visit(node) {
    requireImpact(!(ts.isExportAssignment(node) && node.isExportEquals) &&
      !ts.isImportEqualsDeclaration(node) && !ts.isImportTypeNode(node) &&
      !ts.isModuleDeclaration(node) && !ts.isMetaProperty(node) &&
      node.kind !== ts.SyntaxKind.DeclareKeyword && node.kind !== ts.SyntaxKind.ImportKeyword &&
      node.kind !== ts.SyntaxKind.AnyKeyword &&
      (!ts.isElementAccessExpression(node) || ts.isNumericLiteral(node.argumentExpression) ||
        (ts.isStringLiteral(node.argumentExpression) && node.argumentExpression.text !== "constructor")) &&
      !(ts.isIdentifier(node) && ["require","eval","Function","globalThis","module","constructor","Reflect","Proxy"].includes(node.text)));
    ts.forEachChild(node, visit);
  }
  visit(src);
  return src;
}

function impactEdges(ts, tree, sources, options) {
  const modules = new Map(sources.map(name => [name, impactModule(ts, tree, name, options.get(name))]));
  const edges = new Map();
  const imports = [];
  for (const [name, src] of modules) {
    const opts = options.get(name);
    const row = [];
    const targets = new Map();
    for (const stmt of src.statements) {
      if (!ts.isImportDeclaration(stmt) && !ts.isExportDeclaration(stmt)) continue;
      if (!stmt.moduleSpecifier) continue;
      const literal = stmt.moduleSpecifier;
      requireImpact(ts.isStringLiteral(literal) && !stmt.attributes);
      const spec = literal.text;
      const resolved=impactTarget(ts,tree,src,stmt,opts);
      targets.set(spec,resolved);
      row.push([spec,resolved ? resolved.resolvedFileName.slice(tree.root.length+1) : null]);
    }
    edges.set(name, targets);
    imports.push(row);
  }
  // Use the checker's actual exports, including aliases and recursive stars.
  // No application library or emit is required to check local module links.
  const standard = ts.createSourceFile("/lib.es5.d.ts", fs.readFileSync(
    path.join(__dirname,"lib.es5.d.ts"),"utf8"), ts.ScriptTarget.Latest, true);
  const host = { ...tree.host, useCaseSensitiveFileNames: () => true,
    getNewLine: () => "\n", getDefaultLibFileName: () => "",
    getSourceFile: name => name === standard.fileName ? standard : modules.get(name),
    resolveModuleNames: (names, from) => names.map(s => {
      const target = edges.get(from)?.get(s);
      requireImpact(target !== undefined);
      return target || undefined;
    }),
    writeFile: () => requireImpact(false)
  };
  const programs=new Map();
  for (const src of modules.values()) {
    const settings=options.get(src.fileName);
    if (!programs.has(settings)) {
      requireImpact(programs.size<32);
      const program=ts.createProgram([...sources,standard.fileName], {...settings,noLib:true},host);
      requireImpact(!program.getOptionsDiagnostics().length);
      programs.set(settings,program);
    }
    const program=programs.get(settings);
    const checker=program.getTypeChecker();
    const harness=new Set();
    requireImpact(program.getSourceFile(src.fileName) === src);
    for (const stmt of src.statements) {
      if (!stmt.moduleSpecifier) continue;
      if (edges.get(src.fileName).get(stmt.moduleSpecifier.text)===null) {
        harness.add(stmt.moduleSpecifier.getStart(src));
        continue;
      }
      const target = checker.getSymbolAtLocation(stmt.moduleSpecifier);
      requireImpact(target && target.declarations?.length === 1 &&
        target.declarations[0].fileName === edges.get(src.fileName).get(stmt.moduleSpecifier.text).resolvedFileName);
      const exports = new Set(checker.getExportsOfModule(target).map(s => s.name));
      if (stmt.importClause?.name) requireImpact(exports.has("default"));
      const bindings = stmt.importClause?.namedBindings || stmt.exportClause;
      if (bindings?.elements) {
        for (const x of bindings.elements) requireImpact(exports.has((x.propertyName || x.name).text));
      }
    }
    requireImpact(!program.getSyntacticDiagnostics(src).length &&
      !program.getSemanticDiagnostics(src).some(d => d.category === ts.DiagnosticCategory.Error &&
        !(d.code === 2307 && harness.has(d.start))));
  }
  return imports;
}

function analyzeImpact(input, output) {
  const [major,minor] = process.versions.node.split(".").map(Number);
  requireImpact((major === 22 && minor >= 12) || major === 24 || major === 26);
  const raw = fs.readFileSync(input);
  const request = JSON.parse(raw);
  const ts = require("./compiler.cjs");
  const tree = snapshotHost(ts,request.files);
  const covered = request.files.map(([n])=>n).filter(n => n.endsWith(".ts"));
  const sources = covered.map(n => tree.root + "/" + n);
  const options = impactOptions(ts,tree,sources);
  const imports = impactEdges(ts,tree,sources,options);
  const body = {version:1,nonce:request.nonce,
    request:require("node:crypto").createHash("sha256").update(raw).digest("hex"),
    runtime:process.versions.node,compiler:ts.version,covered,imports};
  const checksum=require("node:crypto").createHash("sha256").update(JSON.stringify(body)).digest("hex");
  const response=JSON.stringify({...body,checksum});
  requireImpact(Buffer.byteLength(response) <= 8*1024*1024);
  fs.writeFileSync(output,response,{flag:"wx", mode:0o600});
}

if (require.main === module) {
  if (process.argv[2] === "--impact") {
    try { analyzeImpact(process.argv[3],process.argv[4]); }
    catch { process.exitCode=1; }
  } else if (process.argv.includes("--session")) {
    const rl = readline.createInterface({
      input: process.stdin,
      crlfDelay: Infinity,
    });
    rl.on("line", (line) => {
      try {
        const result = respondToSessionLine(line);
        process.stdout.write(`${JSON.stringify({ ok: true, result })}\n`);
      } catch (error) {
        process.stdout.write(
          `${JSON.stringify({
            ok: false,
            error: error && error.message ? error.message : String(error),
          })}\n`
        );
      }
    });
  } else {
    try {
      const result = main();
      process.stdout.write(JSON.stringify({ ok: true, result }));
    } catch (error) {
      process.stdout.write(
        JSON.stringify({
          ok: false,
          error: error && error.message ? error.message : String(error),
        })
      );
    }
  }
}

module.exports = {
  main,
  resolveMany,
  resolveImport,
  resolveReexport,
};
