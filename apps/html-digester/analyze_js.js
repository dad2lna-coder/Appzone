"use strict";

/*
 * Parse inline scripts with acorn and collect facts with acorn-walk.
 * Python sends JSON on stdin and reads JSON on stdout.
 * JavaScript structure comes from the AST. Selector strings are read only
 * after the AST says they are static arguments.
 */

const path = require("path");
const acorn = require(path.join(__dirname, "vendor", "acorn.js"));
const walk = require(path.join(__dirname, "vendor", "acorn-walk.js"));

const PARSE = {
  ecmaVersion: "latest",
  ranges: true,
  locations: true,
  allowReturnOutsideFunction: true,
  allowAwaitOutsideFunction: true,
  allowHashBang: true,
};

const WINDOW_NAMES = new Set(["window", "self", "globalThis", "top"]);
const TIMERS = new Set(["setTimeout", "setInterval", "setImmediate"]);
const MUTATORS = new Set([
  "push", "pop", "shift", "unshift", "splice", "sort", "reverse",
  "fill", "copyWithin", "delete", "clear", "set", "add", "append",
]);

function isFunctionNode(node) {
  return !!node && (
    node.type === "FunctionDeclaration" ||
    node.type === "FunctionExpression" ||
    node.type === "ArrowFunctionExpression"
  );
}

function snippet(code, node) {
  let text = code.slice(node.start, node.end).replace(/\s+/g, " ").trim();
  if (text.length > 140) text = text.slice(0, 137) + "...";
  return text;
}

function staticString(node) {
  if (!node) return null;
  if (node.type === "Literal" && typeof node.value === "string") return node.value;
  if (node.type === "TemplateLiteral" && node.expressions.length === 0) {
    return node.quasis[0].value.cooked;
  }
  return null;
}

function addUnique(list, value) {
  if (value != null && !list.includes(value)) list.push(value);
}

function patternNames(pattern, out) {
  if (!pattern) return;
  if (pattern.type === "Identifier") out.push(pattern.name);
  else if (pattern.type === "RestElement") patternNames(pattern.argument, out);
  else if (pattern.type === "AssignmentPattern") patternNames(pattern.left, out);
  else if (pattern.type === "ArrayPattern") {
    for (const el of pattern.elements) if (el) patternNames(el, out);
  } else if (pattern.type === "ObjectPattern") {
    for (const prop of pattern.properties) {
      if (prop.type === "RestElement") patternNames(prop.argument, out);
      else if (prop.type === "Property") patternNames(prop.value, out);
    }
  }
}

function memberProp(node) {
  if (!node || node.type !== "MemberExpression") return null;
  if (!node.computed && node.property.type === "Identifier") return node.property.name;
  if (node.computed) return staticString(node.property);
  return null;
}

function idsFromDomArg(api, text) {
  if (text == null) return [];
  if (api === "getElementById") return [text];
  if (api !== "querySelector" && api !== "querySelectorAll") return [];
  const ids = [];
  const hash = /#([A-Za-z_][\w-]*)/g;
  let match;
  while ((match = hash.exec(text))) {
    if (match.index > 0 && text[match.index - 1] === "\\") continue;
    ids.push(match[1]);
  }
  const attr = /\[id\s*=\s*(?:"([^"]+)"|'([^']+)'|([^\s\]"'=]+))\s*\]/g;
  while ((match = attr.exec(text))) ids.push(match[1] || match[2] || match[3]);
  return ids;
}

function blankFacts() {
  return {
    calls: [],
    reads: [],
    writes: [],
    domIds: [],
    domDynamic: false,
    dynamic: [],
    memberCalls: [],
  };
}

function functionScopeOf(ancestors, startIndex) {
  for (let i = startIndex; i >= 0; i--) {
    const node = ancestors[i];
    if (node.type === "Program" || isFunctionNode(node)) return node;
  }
  return ancestors[0];
}

function lexicalScopeOf(ancestors, startIndex) {
  for (let i = startIndex; i >= 0; i--) {
    const node = ancestors[i];
    if (
      node.type === "Program" ||
      node.type === "BlockStatement" ||
      node.type === "SwitchStatement" ||
      node.type === "ForStatement" ||
      node.type === "ForInStatement" ||
      node.type === "ForOfStatement" ||
      node.type === "CatchClause" ||
      node.type === "StaticBlock" ||
      node.type === "ClassBody" ||
      isFunctionNode(node)
    ) return node;
  }
  return ancestors[0];
}

function assignedName(left) {
  if (!left) return null;
  if (left.type === "Identifier") return left.name;
  if (
    left.type === "MemberExpression" &&
    !left.computed &&
    left.object.type === "Identifier" &&
    WINDOW_NAMES.has(left.object.name)
  ) return memberProp(left);
  return null;
}

function isUseStrict(stmt, code) {
  if (!stmt || stmt.type !== "ExpressionStatement") return false;
  const raw = code.slice(stmt.start, stmt.end).trim().replace(/;+\s*$/, "");
  return raw === '"use strict"' || raw === "'use strict'";
}

function isStringLike(node) {
  if (!node) return false;
  if (node.type === "Literal" && typeof node.value === "string") return true;
  if (node.type === "TemplateLiteral") return true;
  if (node.type === "BinaryExpression" && node.operator === "+") {
    return isStringLike(node.left) || isStringLike(node.right);
  }
  if (node.type === "ParenthesizedExpression") return isStringLike(node.expression);
  return false;
}

function domApi(callee) {
  if (!callee || callee.type !== "MemberExpression") return null;
  const prop = memberProp(callee);
  if (prop === "getElementById" || prop === "querySelector" || prop === "querySelectorAll") return prop;
  return null;
}

function analyzeProgram(code, sourceType, harvest) {
  const ast = acorn.parse(code, Object.assign({}, PARSE, { sourceType: sourceType }));
  const scopes = new WeakMap();

  function bind(scope, name, kind) {
    if (!scope || !name) return;
    let map = scopes.get(scope);
    if (!map) {
      map = new Map();
      scopes.set(scope, map);
    }
    if (!map.has(name)) map.set(name, kind);
  }

  function bindPattern(pattern, scope, kind) {
    const names = [];
    patternNames(pattern, names);
    for (const name of names) bind(scope, name, kind);
  }

  walk.ancestor(ast, {
    FunctionDeclaration(node, _state, ancestors) {
      if (node.id) bind(functionScopeOf(ancestors, ancestors.length - 2), node.id.name, "function");
      for (const param of node.params) bindPattern(param, node, "param");
    },
    FunctionExpression(node) {
      if (node.id) bind(node, node.id.name, "function_name");
      for (const param of node.params) bindPattern(param, node, "param");
    },
    ArrowFunctionExpression(node) {
      for (const param of node.params) bindPattern(param, node, "param");
    },
    VariableDeclaration(node, _state, ancestors) {
      const scope = node.kind === "var"
        ? functionScopeOf(ancestors, ancestors.length - 1)
        : lexicalScopeOf(ancestors, ancestors.length - 1);
      for (const decl of node.declarations) bindPattern(decl.id, scope, node.kind);
    },
    ClassDeclaration(node, _state, ancestors) {
      if (node.id) bind(lexicalScopeOf(ancestors, ancestors.length - 2), node.id.name, "class");
    },
    ClassExpression(node) {
      if (node.id) bind(node, node.id.name, "class_name");
    },
    CatchClause(node) {
      if (node.param) bindPattern(node.param, node, "catch");
    },
  });

  function resolve(name, ancestors) {
    for (let i = ancestors.length - 1; i >= 0; i--) {
      const map = scopes.get(ancestors[i]);
      if (map && map.has(name)) {
        return { level: ancestors[i].type === "Program" ? "program" : "local", kind: map.get(name) };
      }
    }
    return { level: "free", kind: "free" };
  }

  const meta = new WeakMap();
  const inventory = new Set();

  walk.ancestor(ast, {
    FunctionDeclaration(node, _state, ancestors) {
      if (!node.id) return;
      const parent = ancestors[ancestors.length - 2];
      let top = parent && parent.type === "Program";
      if (!top && harvest && parent && (parent.type === "ExportNamedDeclaration" || parent.type === "ExportDefaultDeclaration")) {
        const owner = ancestors[ancestors.length - 3];
        top = !!(owner && owner.type === "Program");
      }
      if (top) {
        inventory.add(node);
        meta.set(node, {
          name: node.id.name,
          kind: "function_declaration",
          binding: "function",
          sourceStart: node.start,
          sourceEnd: node.end,
        });
      }
    },
    FunctionExpression(node, _state, ancestors) {
      tagExprFunction(node, ancestors, node.type === "ArrowFunctionExpression" ? "arrow_function" : "function_expression");
    },
    ArrowFunctionExpression(node, _state, ancestors) {
      tagExprFunction(node, ancestors, "arrow_function");
    },
    ClassDeclaration(node, _state, ancestors) {
      const parent = ancestors[ancestors.length - 2];
      if (parent && parent.type === "Program" && node.id && node.id.name) {
        inventory.add(node);
        meta.set(node, { name: node.id.name, kind: "class_declaration" });
      }
    },
    ClassExpression(node, _state, ancestors) {
      tagExprFunction(node, ancestors, "class_expression");
    },
  });

  function tagExprFunction(node, ancestors, kind) {
    for (let i = 0; i < ancestors.length - 1; i++) {
      if (isFunctionNode(ancestors[i])) return;
    }
    const parent = ancestors[ancestors.length - 2];
    if (!parent) return;
    if (parent.type === "VariableDeclarator" && parent.init === node && parent.id && parent.id.type === "Identifier") {
      const decl = ancestors[ancestors.length - 3];
      const owner = ancestors[ancestors.length - 4];
      let top = decl && decl.type === "VariableDeclaration" && owner && owner.type === "Program";
      if (!top && harvest && decl && decl.type === "VariableDeclaration" && owner && owner.type === "ExportNamedDeclaration") {
        const exported = ancestors[ancestors.length - 5];
        top = !!(exported && exported.type === "Program");
      }
      if (top) {
        inventory.add(node);
        let sourceStart = decl.start;
        let sourceEnd = decl.end;
        let sourcePrefix = null;
        let sourceSuffix = null;
        let summaryStart = decl.start;
        if (decl.declarations.length > 1) {
          // `let a = 1, f = () => {};` -> `let f = () => {};` (own keyword, no other declarators).
          sourceStart = parent.start;
          sourceEnd = parent.end;
          sourcePrefix = decl.kind + " ";
          sourceSuffix = ";";
          if (decl.declarations[0] !== parent) summaryStart = parent.start;
        }
        meta.set(node, {
          name: parent.id.name,
          kind: kind,
          binding: "var",
          sourceStart: sourceStart,
          sourceEnd: sourceEnd,
          sourcePrefix: sourcePrefix,
          sourceSuffix: sourceSuffix,
          summaryStart: summaryStart,
        });
      }
      return;
    }
    if (parent.type === "AssignmentExpression" && parent.right === node) {
      const expr = ancestors[ancestors.length - 3];
      const owner = ancestors[ancestors.length - 4];
      const name = assignedName(parent.left);
      if (name && expr && expr.type === "ExpressionStatement" && owner && owner.type === "Program") {
        inventory.add(node);
        meta.set(node, {
          name: name,
          kind: kind,
          binding: "assign",
          sourceStart: node.start,
          sourceEnd: node.end,
        });
      }
    }
  }

  const fnFacts = new WeakMap();
  for (const node of inventory) fnFacts.set(node, blankFacts());
  const stmtFacts = new Map();
  for (const stmt of ast.body) stmtFacts.set(stmt, blankFacts());

  function ownerFacts(ancestors) {
    let fn = null;
    for (let i = 0; i < ancestors.length; i++) {
      if (inventory.has(ancestors[i])) fn = ancestors[i];
    }
    if (fn) return fnFacts.get(fn);
    for (const node of ancestors) {
      if (stmtFacts.has(node)) return stmtFacts.get(node);
    }
    return null;
  }

  function sharedLevel(name, ancestors) {
    const found = resolve(name, ancestors);
    return found.level === "local" ? null : found.level;
  }

  function climbAssign(node, ancestors) {
    let current = node;
    for (let i = ancestors.length - 2; i >= 0; i--) {
      const parent = ancestors[i];
      if (parent.type === "AssignmentExpression" && parent.left === current) return parent;
      if (parent.type === "UpdateExpression" && parent.argument === current) return parent;
      if ((parent.type === "ForInStatement" || parent.type === "ForOfStatement") && parent.left === current) return parent;
      if (parent.type === "UnaryExpression" && parent.operator === "delete" && parent.argument === current) return parent;
      if (
        parent.type === "ArrayPattern" ||
        parent.type === "ObjectPattern" ||
        parent.type === "RestElement" ||
        parent.type === "ParenthesizedExpression" ||
        parent.type === "ChainExpression"
      ) {
        current = parent;
        continue;
      }
      if (parent.type === "AssignmentPattern" && parent.left === current) {
        current = parent;
        continue;
      }
      if (parent.type === "Property" && parent.value === current) {
        current = parent;
        continue;
      }
      return null;
    }
    return null;
  }

  function noteSharedWrite(facts, name, ancestors, alsoRead) {
    if (!facts || !sharedLevel(name, ancestors)) return;
    addUnique(facts.writes, name);
    if (alsoRead) addUnique(facts.reads, name);
  }

  function rootMemberMutation(ident, ancestors) {
    const parent = ancestors[ancestors.length - 2];
    if (!parent || parent.type !== "MemberExpression" || parent.object !== ident) return false;
    let top = parent;
    for (let i = ancestors.length - 3; i >= 0; i--) {
      const next = ancestors[i];
      if (next.type === "MemberExpression" && next.object === top) {
        top = next;
        continue;
      }
      if (next.type === "ChainExpression" && next.expression === top) {
        top = next;
        continue;
      }
      if (next.type === "AssignmentExpression" && next.left === top) return true;
      if (next.type === "UpdateExpression" && next.argument === top) return true;
      if (next.type === "UnaryExpression" && next.operator === "delete" && next.argument === top) return true;
      return false;
    }
    return false;
  }

  function rootMutatingCall(ident, ancestors) {
    const parent = ancestors[ancestors.length - 2];
    if (!parent || parent.type !== "MemberExpression" || parent.object !== ident) return false;
    let top = parent;
    for (let i = ancestors.length - 3; i >= 0; i--) {
      const next = ancestors[i];
      if (next.type === "MemberExpression" && next.object === top) {
        top = next;
        continue;
      }
      if (next.type === "ChainExpression" && next.expression === top) {
        top = next;
        continue;
      }
      if (next.type === "CallExpression" && next.callee === top) {
        const prop = memberProp(top);
        return !!(prop && MUTATORS.has(prop));
      }
      return false;
    }
    return false;
  }

  function windowIdent(node, ancestors) {
    if (!node || node.type !== "Identifier" || !WINDOW_NAMES.has(node.name)) return false;
    return resolve(node.name, ancestors).level !== "local";
  }

  function noteCall(callee, callNode, facts, ancestors) {
    if (callee.type === "Identifier") {
      if (resolve(callee.name, ancestors).level === "local") return;
      addUnique(facts.calls, callee.name);
      return;
    }
    if (callee.type === "MemberExpression" && !callee.computed) {
      const prop = memberProp(callee);
      if (prop && callee.object.type === "Identifier" && callee.object.name === "document") {
        addUnique(facts.memberCalls, "document." + prop);
      }
      if (prop && windowIdent(callee.object, ancestors)) addUnique(facts.calls, prop);
    }
  }

  function noteDom(callNode, facts) {
    const api = domApi(callNode.callee);
    if (!api) return;
    const arg = callNode.arguments && callNode.arguments[0];
    const text = staticString(arg);
    if (text == null) {
      facts.domDynamic = true;
      facts.dynamic.push({ kind: "dynamic_dom", line: callNode.loc.start.line, snippet: snippet(code, callNode) });
      return;
    }
    for (const id of idsFromDomArg(api, text)) addUnique(facts.domIds, id);
    if (harvest && text != null && (api === "querySelector" || api === "querySelectorAll")) {
      if (!facts.selectors) facts.selectors = [];
      addUnique(facts.selectors, text);
    }
  }

  function noteTimer(callNode, facts, ancestors) {
    let name = null;
    const callee = callNode.callee;
    if (callee.type === "Identifier" && TIMERS.has(callee.name) && resolve(callee.name, ancestors).level !== "local") {
      name = callee.name;
    } else if (callee.type === "MemberExpression" && !callee.computed && windowIdent(callee.object, ancestors)) {
      const prop = memberProp(callee);
      if (prop && TIMERS.has(prop)) name = prop;
    }
    if (!name) return;
    const arg = callNode.arguments && callNode.arguments[0];
    if (arg && isStringLike(arg)) {
      facts.dynamic.push({ kind: "string_call", line: callNode.loc.start.line, snippet: snippet(code, callNode), via: name });
    }
  }

  function mentionsEval(node) {
    let found = false;
    walk.simple(node, {
      Identifier(ident) {
        if (ident.name === "eval") found = true;
      },
    });
    return found;
  }

  walk.ancestor(ast, {
    Identifier(node, _state, ancestors) {
      const parent = ancestors[ancestors.length - 2];
      if (!parent) return;
      if (parent.type === "MemberExpression" && parent.property === node && !parent.computed) return;
      if (parent.type === "Property" && parent.key === node && parent.key !== parent.value) return;
      if ((parent.type === "MethodDefinition" || parent.type === "PropertyDefinition") && parent.key === node && !parent.computed) return;
      if ((parent.type === "BreakStatement" || parent.type === "ContinueStatement") && parent.label === node) return;
      if (parent.type === "LabeledStatement" && parent.label === node) return;
      if (parent.type === "MetaProperty") return;
      if (parent.type === "CallExpression" && parent.callee === node) return;
      const facts = ownerFacts(ancestors);
      if (!facts || !sharedLevel(node.name, ancestors)) return;
      const assign = climbAssign(node, ancestors);
      if (assign && assign.type === "UpdateExpression" && assign.argument === node) {
        noteSharedWrite(facts, node.name, ancestors, true);
        return;
      }
      if (assign && (assign.type === "ForInStatement" || assign.type === "ForOfStatement") && assign.left === node) {
        noteSharedWrite(facts, node.name, ancestors, false);
        return;
      }
      addUnique(facts.reads, node.name);
      if (rootMemberMutation(node, ancestors) || rootMutatingCall(node, ancestors)) addUnique(facts.writes, node.name);
    },
    VariablePattern(node, _state, ancestors) {
      if (!node || node.type !== "Identifier") return;
      const facts = ownerFacts(ancestors);
      const assign = climbAssign(node, ancestors);
      if (!facts || !assign || assign.type === "ForInStatement" || assign.type === "ForOfStatement") return;
      if (assign.type === "AssignmentExpression") {
        noteSharedWrite(facts, node.name, ancestors, assign.operator !== "=");
      } else if (assign.type === "UpdateExpression" || assign.type === "UnaryExpression") {
        noteSharedWrite(facts, node.name, ancestors, true);
      }
    },
    CallExpression(node, _state, ancestors) {
      const facts = ownerFacts(ancestors);
      if (!facts) return;
      noteCall(node.callee, node, facts, ancestors);
      noteDom(node, facts);
      noteTimer(node, facts, ancestors);
      const callee = node.callee;
      const evalCall = (callee.type === "Identifier" && callee.name === "eval" && resolve(callee.name, ancestors).level !== "local") ||
        (callee.type === "MemberExpression" && memberProp(callee) === "eval" && windowIdent(callee.object, ancestors)) ||
        (callee.type === "SequenceExpression" && mentionsEval(callee));
      if (evalCall) facts.dynamic.push({ kind: "eval", line: node.loc.start.line, snippet: snippet(code, node) });
    },
    NewExpression(node, _state, ancestors) {
      const facts = ownerFacts(ancestors);
      if (!facts) return;
      const callee = node.callee;
      const isCtor = (callee.type === "Identifier" && callee.name === "Function" && resolve("Function", ancestors).level !== "local") ||
        (callee.type === "MemberExpression" && memberProp(callee) === "Function" && windowIdent(callee.object, ancestors));
      if (isCtor) facts.dynamic.push({ kind: "new_Function", line: node.loc.start.line, snippet: snippet(code, node) });
    },
    MemberExpression(node, _state, ancestors) {
      if (!node.computed || !windowIdent(node.object, ancestors)) return;
      const facts = ownerFacts(ancestors);
      if (!facts) return;
      facts.dynamic.push({
        kind: "window_bracket",
        line: node.loc.start.line,
        snippet: snippet(code, node),
        name: staticString(node.property),
      });
    },
  });

  function definedByStatement(stmt) {
    const functions = [];
    const bindings = [];
    const initWrites = [];
    if (stmt.type === "FunctionDeclaration" && stmt.id) {
      functions.push({ name: stmt.id.name, kind: "function_declaration" });
      bindings.push({ name: stmt.id.name, kind: "function" });
    } else if (stmt.type === "ClassDeclaration" && stmt.id) {
      bindings.push({ name: stmt.id.name, kind: "class" });
    } else if (stmt.type === "VariableDeclaration") {
      for (const decl of stmt.declarations) {
        const names = [];
        patternNames(decl.id, names);
        const initFn = decl.init && (decl.init.type === "FunctionExpression" || decl.init.type === "ArrowFunctionExpression");
        for (const name of names) {
          bindings.push({ name: name, kind: stmt.kind });
          if (decl.init) initWrites.push(name);
        }
        if (initFn && decl.id.type === "Identifier") {
          functions.push({
            name: decl.id.name,
            kind: decl.init.type === "ArrowFunctionExpression" ? "arrow_function" : "function_expression",
          });
        }
      }
    } else if (stmt.type === "ExpressionStatement" && stmt.expression.type === "AssignmentExpression") {
      const right = stmt.expression.right;
      const name = assignedName(stmt.expression.left);
      if (name && right && (right.type === "FunctionExpression" || right.type === "ArrowFunctionExpression")) {
        functions.push({
          name: name,
          kind: right.type === "ArrowFunctionExpression" ? "arrow_function" : "function_expression",
        });
        initWrites.push(name);
      }
    }
    return { functions: functions, bindings: bindings, initWrites: initWrites };
  }

  function nestedNames(fnNode) {
    const names = [];
    if (!fnNode.body) return names;
    walk.simple(fnNode.body, {
      FunctionDeclaration(inner) {
        if (inner.id && inner.id.name) names.push(inner.id.name);
      },
    });
    return names;
  }

  const statements = ast.body.map((stmt, index) => {
    const facts = stmtFacts.get(stmt) || blankFacts();
    const defined = definedByStatement(stmt);
    return {
      index: index,
      type: stmt.type,
      start: stmt.start,
      end: stmt.end,
      startLine: stmt.loc.start.line,
      endLine: stmt.loc.end.line,
      hoistable: stmt.type === "FunctionDeclaration" && !!(stmt.id && stmt.id.name),
      functions: defined.functions,
      bindings: defined.bindings,
      calls: facts.calls,
      reads: facts.reads,
      writes: facts.writes.concat(defined.initWrites.filter((name) => !facts.writes.includes(name))),
      domIds: facts.domIds,
      domDynamic: facts.domDynamic,
      dynamic: facts.dynamic,
      memberCalls: facts.memberCalls,
    };
  });

  const functions = [];
  for (const node of inventory) {
    const info = meta.get(node);
    const facts = fnFacts.get(node) || blankFacts();
    if (!info) continue;
    const params = [];
    patternNamesList(node.params || [], params);
    const record = {
      name: info.name,
      kind: info.kind,
      start: node.start,
      end: node.end,
      startLine: node.loc.start.line,
      endLine: node.loc.end.line,
      params: params,
      calls: facts.calls,
      reads: facts.reads,
      writes: facts.writes,
      domIds: facts.domIds,
      domDynamic: facts.domDynamic,
      dynamic: facts.dynamic,
      memberCalls: facts.memberCalls,
      nested: nestedNames(node),
    };
    if (harvest) {
      record.binding = info.binding || "";
      record.sourceStart = info.sourceStart == null ? node.start : info.sourceStart;
      record.sourceEnd = info.sourceEnd == null ? node.end : info.sourceEnd;
      record.selectors = facts.selectors || [];
      record.returns = inferReturns(node);
      record.summaryStart = info.summaryStart == null ? record.sourceStart : info.summaryStart;
      if (info.sourcePrefix != null) {
        record.sourcePrefix = info.sourcePrefix;
        record.sourceSuffix = info.sourceSuffix || "";
      }
      record.norm = tokenNorm(
        (record.sourcePrefix || "") + code.slice(record.sourceStart, record.sourceEnd) + (record.sourceSuffix || "")
      );
    }
    functions.push(record);
  }
  functions.sort((a, b) => a.start - b.start || a.name.localeCompare(b.name));

  // acorn offsets count UTF-16 units; Python indexes count code points. Convert before returning.
  const toIndex = codePointIndexer(code);
  for (const stmt of statements) {
    stmt.start = toIndex(stmt.start);
    stmt.end = toIndex(stmt.end);
  }
  for (const record of functions) {
    record.start = toIndex(record.start);
    record.end = toIndex(record.end);
    if (record.sourceStart != null) record.sourceStart = toIndex(record.sourceStart);
    if (record.sourceEnd != null) record.sourceEnd = toIndex(record.sourceEnd);
    if (record.summaryStart != null) record.summaryStart = toIndex(record.summaryStart);
  }

  const bindings = [];
  const programMap = scopes.get(ast) || new Map();
  for (const [name, kind] of programMap) bindings.push({ name: name, kind: kind });

  return {
    ok: true,
    error: null,
    sourceType: sourceType,
    strict: ast.body.length > 0 && isUseStrict(ast.body[0], code),
    bindings: bindings,
    functions: functions,
    statements: statements,
  };
}

function codePointIndexer(code) {
  if (!/[\uD800-\uDBFF][\uDC00-\uDFFF]/.test(code)) return (offset) => offset;
  const map = new Int32Array(code.length + 1);
  let point = 0;
  for (let i = 0; i < code.length; i++) {
    map[i] = point;
    const unit = code.charCodeAt(i);
    if (unit >= 0xd800 && unit <= 0xdbff && i + 1 < code.length) {
      const next = code.charCodeAt(i + 1);
      if (next >= 0xdc00 && next <= 0xdfff) {
        i++;
        map[i] = point;
      }
    }
    point++;
  }
  map[code.length] = point;
  return (offset) => map[offset];
}

function patternNamesList(params, out) {
  for (const param of params) patternNames(param, out);
}

function exprKind(node) {
  if (!node) return "undefined";
  if (node.type === "ParenthesizedExpression") return exprKind(node.expression);
  if (node.type === "Literal") {
    if (node.value === null) return "null";
    if (node.regex) return "regexp";
    const kind = typeof node.value;
    if (kind === "string" || kind === "number" || kind === "boolean") return kind;
    return null;
  }
  if (node.type === "TemplateLiteral") return "string";
  if (node.type === "ArrayExpression") return "array";
  if (node.type === "ObjectExpression") return "object";
  if (node.type === "Identifier" && node.name === "undefined") return "undefined";
  if (node.type === "UnaryExpression" && node.operator === "void") return "undefined";
  if (node.type === "BinaryExpression" && node.operator === "+") {
    const left = exprKind(node.left);
    const right = exprKind(node.right);
    if (left === "string" || right === "string") return "string";
    if (left === "number" && right === "number") return "number";
    return null;
  }
  if (node.type === "BinaryExpression" && "-*/%**&|^".includes(node.operator)) return "number";
  if (node.type === "BinaryExpression" && ["<<", ">>", ">>>"].includes(node.operator)) return "number";
  return null;
}

function flattenReturn(expr) {
  if (!expr) return ["undefined"];
  if (expr.type === "ParenthesizedExpression") return flattenReturn(expr.expression);
  if (expr.type === "ConditionalExpression") {
    const left = flattenReturn(expr.consequent);
    const right = flattenReturn(expr.alternate);
    if (!left || !right) return null;
    return left.concat(right);
  }
  if (expr.type === "SequenceExpression" && expr.expressions.length) {
    return flattenReturn(expr.expressions[expr.expressions.length - 1]);
  }
  if (expr.type === "BinaryExpression" && expr.operator === "+") {
    const left = flattenReturn(expr.left);
    const right = flattenReturn(expr.right);
    if ((left && left.indexOf("string") >= 0) || (right && right.indexOf("string") >= 0)) return ["string"];
    if (left && right && left.every((kind) => kind === "number") && right.every((kind) => kind === "number")) {
      return ["number"];
    }
    return null;
  }
  const kind = exprKind(expr);
  return kind ? [kind] : null;
}

function inferReturns(fnNode) {
  const kinds = [];
  let unknown = false;
  let saw = false;
  function add(kind) {
    if (kind && kinds.indexOf(kind) < 0) kinds.push(kind);
  }
  function note(expr) {
    saw = true;
    const found = flattenReturn(expr);
    if (!found) {
      unknown = true;
      return;
    }
    for (const kind of found) add(kind);
  }
  function walkBody(node) {
    if (!node || typeof node.type !== "string") return;
    if (isFunctionNode(node)) return;
    if (node.type === "ReturnStatement") note(node.argument);
    for (const key of Object.keys(node)) {
      if (key === "loc" || key === "range" || key === "start" || key === "end") continue;
      const child = node[key];
      if (!child || typeof child !== "object") continue;
      if (Array.isArray(child)) {
        for (const item of child) if (item && typeof item.type === "string") walkBody(item);
      } else if (typeof child.type === "string") walkBody(child);
    }
  }
  if (fnNode.type === "ArrowFunctionExpression" && fnNode.body && fnNode.body.type !== "BlockStatement") {
    note(fnNode.body);
  } else if (fnNode.body) {
    walkBody(fnNode.body);
  }
  return { saw: saw, unknown: unknown, kinds: kinds };
}

function tokenNorm(code) {
  try {
    const keys = [];
    const tokenizer = acorn.tokenizer(code, PARSE);
    while (true) {
      const token = tokenizer.getToken();
      if (token.type === acorn.tokTypes.eof || token.type.label === "eof") break;
      keys.push(token.type.label + ":" + (token.value == null ? "" : String(token.value)));
    }
    return keys.join("\n");
  } catch (err) {
    return "";
  }
}

function analyzeCode(code, harvest) {
  try {
    return analyzeProgram(code, "script", harvest);
  } catch (scriptError) {
    try {
      const result = analyzeProgram(code, "module", harvest);
      result.sourceType = "module";
      return result;
    } catch (moduleError) {
      return {
        ok: false,
        error: String(scriptError && scriptError.message ? scriptError.message : scriptError),
        sourceType: "script",
        strict: false,
        bindings: [],
        functions: [],
        statements: [],
      };
    }
  }
}

function analyzeHandler(code) {
  let ast;
  try {
    ast = acorn.parse(code, Object.assign({}, PARSE, { sourceType: "script" }));
  } catch (err) {
    return {
      ok: false,
      error: String(err && err.message ? err.message : err),
      calls: [],
      reads: [],
      dynamic: [],
      domIds: [],
    };
  }
  const locals = new Set(["event"]);
  walk.ancestor(ast, {
    VariableDeclaration(node) {
      for (const decl of node.declarations) patternNames(decl.id, pushTo(locals));
    },
    FunctionDeclaration(node) {
      if (node.id) locals.add(node.id.name);
    },
  });
  const facts = blankFacts();
  walk.ancestor(ast, {
    Identifier(node, _state, ancestors) {
      if (locals.has(node.name)) return;
      const parent = ancestors[ancestors.length - 2];
      if (parent && parent.type === "MemberExpression" && parent.property === node && !parent.computed) return;
      if (parent && parent.type === "Property" && parent.key === node && parent.key !== parent.value) return;
      if (parent && parent.type === "CallExpression" && parent.callee === node) return;
      addUnique(facts.reads, node.name);
    },
    CallExpression(node) {
      const callee = node.callee;
      if (callee.type === "Identifier" && !locals.has(callee.name)) addUnique(facts.calls, callee.name);
      if (callee.type === "MemberExpression" && !callee.computed && callee.object.type === "Identifier" && WINDOW_NAMES.has(callee.object.name)) {
        addUnique(facts.calls, memberProp(callee));
      }
      const api = domApi(callee);
      if (api) {
        const text = staticString(node.arguments && node.arguments[0]);
        if (text == null) facts.dynamic.push({ kind: "dynamic_dom", line: node.loc.start.line, snippet: snippet(code, node) });
        else for (const id of idsFromDomArg(api, text)) addUnique(facts.domIds, id);
      }
      if (callee.type === "Identifier" && callee.name === "eval") {
        facts.dynamic.push({ kind: "eval", line: node.loc.start.line, snippet: snippet(code, node) });
      }
      if (callee.type === "Identifier" && TIMERS.has(callee.name) && node.arguments[0] && isStringLike(node.arguments[0])) {
        facts.dynamic.push({ kind: "string_call", line: node.loc.start.line, snippet: snippet(code, node), via: callee.name });
      }
    },
    NewExpression(node) {
      if (node.callee && node.callee.type === "Identifier" && node.callee.name === "Function") {
        facts.dynamic.push({ kind: "new_Function", line: node.loc.start.line, snippet: snippet(code, node) });
      }
    },
    MemberExpression(node) {
      if (!node.computed) return;
      if (!(node.object.type === "Identifier" && WINDOW_NAMES.has(node.object.name))) return;
      facts.dynamic.push({
        kind: "window_bracket",
        line: node.loc.start.line,
        snippet: snippet(code, node),
        name: staticString(node.property),
      });
    },
  });
  return { ok: true, error: null, calls: facts.calls, reads: facts.reads, dynamic: facts.dynamic, domIds: facts.domIds };
}

function pushTo(set) {
  const list = [];
  list.push = (name) => { set.add(name); return 1; };
  return list;
}

function analyze(request) {
  const harvest = !!request.harvest;
  return {
    scripts: (request.scripts || []).map((script) => {
      const result = analyzeCode(String(script.code || ""), harvest);
      result.id = script.id;
      return result;
    }),
    handlers: (request.handlers || []).map((handler) => {
      const result = analyzeHandler(String(handler.code || ""));
      result.id = handler.id;
      return result;
    }),
  };
}

let input = "";
process.stdin.setEncoding("utf8");
process.stdin.on("data", (chunk) => { input += chunk; });
process.stdin.on("end", () => {
  try {
    process.stdout.write(JSON.stringify(analyze(JSON.parse(input || "{}"))));
  } catch (err) {
    process.stderr.write(String(err && err.stack ? err.stack : err));
    process.exit(1);
  }
});
