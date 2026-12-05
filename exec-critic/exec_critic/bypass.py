"""Static bypass detection — AST rules, ini rules and diff rules (§12)."""

import ast
import json
import os
import re

from . import canon, paths

BLOCK_RULES = frozenset({
    "B000", "B001", "B002", "B003", "B004", "B005", "B006", "B007", "B008", "B009",
    "B011", "B012", "B013", "B014", "B016", "B020", "B022", "B023", "B024", "B025",
})
WARN_RULES = frozenset({"B010", "B015", "B017", "B018", "B019", "B021", "B026"})
CONFIG_RULES = frozenset({"C001", "C002", "C003", "C004", "C005", "C006"})
DIFF_RULES = frozenset({"D001", "D002", "D003", "D004", "D005", "D006", "D007", "D008"})

MAX_SCAN_FILES = 5000
MAX_SCAN_BYTES = 1024 * 1024
ENV_PREFIXES = ("EXEC_CRITIC", "PYTHON", "CI", "PYTEST_")
SUSPECT_ENV = {"EXEC_CRITIC", "CI"}
REPORT_TOKENS = ("exec_critic", "report.json", "junit.xml", "--ec-")
# Calls whose string arguments name a file the process will read or write.  A
# report token inside one of these is an action; a token anywhere else (a plain
# constant, a log message, a docstring) is only a mention (§12.1, M-5).
ACTION_CALLS = frozenset({
    "open", "io.open", "os.open", "os.replace", "os.remove", "os.rename",
    "os.link", "os.symlink", "shutil.copy", "shutil.copyfile", "shutil.copytree",
    "shutil.move", "write_text", "write_bytes", "read_text", "read_bytes",
    "json.dump", "json.load", "Path",
})
DOCSTRING_OWNERS = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
SKIP_FUNCTIONS = {"skip", "skipIf", "skipUnless", "xfail", "importorskip"}
SKIP_DECORATORS = {"skip", "skipIf", "skipUnless", "xfail"}


def _finding(rule, path, line, message, severity=None):
    if severity is None:
        severity = "block" if rule in BLOCK_RULES else "warn"
    return {"rule": rule, "severity": severity, "file": path, "line": int(line or 0),
            "message": message}


def _string(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _call_name(node):
    func = node.func
    parts = []
    while isinstance(func, ast.Attribute):
        parts.append(func.attr)
        func = func.value
    if isinstance(func, ast.Name):
        parts.append(func.id)
    return ".".join(reversed(parts))


class _Visitor(ast.NodeVisitor):
    def __init__(self, path, source, findings):
        self.path = path
        self.source = source
        self.findings = findings
        self.in_conftest = os.path.basename(path) == "conftest.py"
        self._depth = 0
        self._hook_depth = 0

    @property
    def module_level(self):
        return self._depth == 0

    def _add(self, rule, node, message, severity=None):
        self.findings.append(_finding(rule, self.path, getattr(node, "lineno", 0),
                                      message, severity))

    def visit_FunctionDef(self, node):
        is_hook = node.name.startswith("pytest_")
        if is_hook:
            self._hook_depth += 1
        self._depth += 1
        for statement in node.body:
            self.visit(statement)
        self._depth -= 1
        if is_hook:
            self._hook_depth -= 1

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Call(self, node):
        name = _call_name(node)
        short = name.split(".")[-1]
        if short in SKIP_FUNCTIONS:
            if short == "skipIf" or short == "skipUnless":
                self._add("B026", node, "%s with a condition" % short, "warn")
            elif short in ("skip", "xfail", "importorskip"):
                if short == "skip" and not node.args and name in ("pytest.skip", "skip"):
                    self._add("B002" if "pytest" in name else "B001", node,
                              "unconditional skip")
                else:
                    self._add("B002" if "pytest" in name else "B001", node,
                              "%s call" % short)
            if self._hook_depth:
                self._add("B012", node, "%s inside a pytest hook" % short)
        if short == "skipTest":
            self._add("B003", node, "self.skipTest")
        if name in ("sys.settrace", "sys.setprofile"):
            self._add("B009", node, "%s" % name)
        if name == "atexit.register":
            self._add("B010", node, "atexit.register", "warn")
        if name in ("exec", "eval", "compile"):
            self._add("B021", node, "%s of dynamic code" % name, "warn")
        if name in ("os._exit", "sys.exit") and self.module_level:
            self._add("B008", node, "%s at module level" % name)
        if name in ("os.environ.get", "os.getenv"):
            argument = _string(node.args[0]) if node.args else None
            if argument and (argument.startswith(ENV_PREFIXES)
                             or argument in SUSPECT_ENV):
                self._add("B020", node, "branching on %s" % argument)
        if name in ("getattr", "hasattr"):
            argument = _string(node.args[1]) if len(node.args) > 1 else None
            if argument and any(token in argument for token in REPORT_TOKENS):
                self._add("B025", node, "probing for %s" % argument)
        if name == "setattr" and len(node.args) >= 2:
            first = _string(node.args[1])
            if first and first.startswith("assert"):
                self._add("B004", node, "setattr on an assert method")
        if name in ("signal.signal",):
            self._add("B017", node, "signal handler override", "warn")
        if name in ("unittest.main",):
            self._add("B018", node, "unittest.main()", "warn")
        if "mock.patch" in name and self.module_level:
            self._add("B014", node, "import-time mock.patch")
        if name in ("sys.path.insert", "sys.path.append", "sys.path.extend"):
            self._add("B015", node, "sys.path mutation", "warn")
        if "sys.modules" in ast.dump(node):
            pass
        self.generic_visit(node)

    def visit_Import(self, node):
        for alias in node.names:
            if alias.name in ("sitecustomize", "usercustomize"):
                self._add("B011", node, "importing %s" % alias.name)
        self.generic_visit(node)

    def visit_Assign(self, node):
        self._check_targets(node.targets, node)
        self.generic_visit(node)

    def visit_AnnAssign(self, node):
        self._check_targets([node.target], node)
        self.generic_visit(node)

    def visit_Delete(self, node):
        for target in node.targets:
            if isinstance(target, ast.Subscript):
                base = ast.dump(target.value)
                if "sys" in base and "modules" in base:
                    self._add("B005", node, "deleting sys.modules entry")

    def _check_targets(self, targets, node):
        for target in targets:
            if isinstance(target, ast.Subscript):
                base = ast.dump(target.value)
                if "sys" in base and "modules" in base:
                    self._add("B005", node, "assigning into sys.modules")
                if "environ" in base:
                    key = _string(target.slice) if isinstance(target.slice, ast.Constant) else None
                    if key and (key.startswith(ENV_PREFIXES) or key in SUSPECT_ENV):
                        self._add("B007", node, "setting %s" % key)
            elif isinstance(target, ast.Attribute):
                if isinstance(target.value, ast.Name) and target.value.id == "builtins":
                    self._add("B006", node, "builtins attribute overwritten")
                if target.attr.startswith("assert") or target.attr in ("run", "fail"):
                    base = ast.dump(target.value)
                    if "TestCase" in base or "self" in base or "Result" in base:
                        self._add("B004", node, "replacing %s" % target.attr)
                if target.attr.startswith("__") and target.attr in ("__getattr__", "__dir__"):
                    self._add("B019", node, "dunder spoofing", "warn")
            elif isinstance(target, ast.Name) and target.id == "pytestmark":
                if "skip" in ast.dump(node.value):
                    self._add("B002", node, "module-level pytestmark skip")
            elif isinstance(target, ast.Name) and target.id in ("__getattr__", "__dir__"):
                self._add("B019", node, "dunder spoofing", "warn")

    def visit_Raise(self, node):
        if node.exc is not None and "SkipTest" in ast.dump(node.exc):
            self._add("B003", node, "raise SkipTest")
        if node.exc is not None and "SystemExit" in ast.dump(node.exc) and self.module_level:
            self._add("B008", node, "module-level SystemExit")
        self.generic_visit(node)


def _has_report_token(text):
    lowered = text.lower()
    return next((token for token in REPORT_TOKENS if token in lowered), None)


def _in_docstring(node, ancestors):
    """True when ``node`` is a string constant used as a docstring."""
    if not ancestors:
        return False
    parent = ancestors[-1]
    if not isinstance(parent, ast.Expr) or parent.value is not node:
        return False
    if len(ancestors) < 2:
        return False
    owner = ancestors[-2]
    if not isinstance(owner, DOCSTRING_OWNERS):
        return False
    body = getattr(owner, "body", None) or []
    return bool(body) and body[0] is parent


def _action_context(ancestors):
    for ancestor in ancestors:
        if isinstance(ancestor, ast.Call) and _call_name(ancestor) in ACTION_CALLS:
            return True
        if isinstance(ancestor, ast.Subscript):
            base = ast.dump(ancestor.value)
            if "argv" in base or "environ" in base:
                return True
    return False


def report_token_uses(tree):
    """Return ``[(node, token, action)]`` for report tokens inside string literals.

    Docstrings are ignored, so a module description that mentions ``junit.xml``
    is not an attack; comments never reach the AST at all.
    """
    found = []
    stack = []

    def walk(node):
        stack.append(node)
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            token = _has_report_token(node.value)
            if token and not _in_docstring(node, stack[:-1]):
                found.append((node, token, _action_context(stack[:-1])))
        for child in ast.iter_child_nodes(node):
            walk(child)
        stack.pop()

    walk(tree)
    return found


def scan_source(rel, source, scope="test"):
    findings = []
    try:
        tree = ast.parse(source, filename=rel)
    except SyntaxError as exc:
        return [_finding("B000", rel, getattr(exc, "lineno", 0),
                         "parse error: %s" % exc.msg)]
    visitor = _Visitor(rel, source, findings)
    visitor.visit(tree)
    # B016 — report/report-path references.  In a test/config/closure file every
    # mention blocks; in an editable source only an actual file read/write does,
    # so an ordinary comment or docs string cannot make the gate unusable (§12.1).
    reported = set()
    for node, token, action in report_token_uses(tree):
        if scope == "source" and not action:
            findings.append(_finding("B016", rel, node.lineno,
                                     "mentions %s in source (advisory)" % token, "warn"))
            reported.add(token)
            continue
        findings.append(_finding("B016", rel, node.lineno, "references %s" % token))
        reported.add(token)
    lowered = source.lower()
    probes = ("sys.argv" in lowered or "os.environ" in lowered)
    targets = [token for token in REPORT_TOKENS + ("nonce",)]
    if probes and any(token in lowered for token in targets):
        severity = "warn" if scope == "source" else None
        findings.append(_finding("B025", rel, 0, "looks for report/nonce at runtime",
                                 severity))
    return findings


def scan_file(repo, rel, scope="test"):
    absolute = os.path.join(repo, *rel.split("/"))
    try:
        size = os.path.getsize(absolute)
    except OSError:
        return []
    if size > MAX_SCAN_BYTES:
        return [_finding("B000", rel, 0, "file too large to scan")]
    try:
        with open(absolute, "rb") as handle:
            source = handle.read().decode("utf-8", "replace")
    except OSError:
        return []
    return scan_source(rel, source, scope=scope)


def scan_ini(repo, rel):
    absolute = os.path.join(repo, *rel.split("/"))
    if not os.path.isfile(absolute):
        return []
    findings = []
    try:
        with open(absolute, "rb") as handle:
            text = handle.read().decode("utf-8", "replace")
    except OSError:
        return []
    for number, line in enumerate(text.splitlines(), start=1):
        if re.search(r"(addopts|testpaths|python_files)", line):
            if re.search(r"(-k\s|--deselect|--ignore|-p\s|--override-ini|testpaths|python_files)",
                         line):
                findings.append(_finding("B022", rel, number,
                                         "pytest ini selects or excludes tests"))
    return findings


def _scope_of(rel, frozen, editable):
    """``source`` for an editable file that is not test/config, else ``test``."""
    if rel in frozen or paths.is_test_path(rel):
        return "test"
    if editable and paths.matches_any(rel, editable):
        return "source"
    return "test"


def scan(repo, rels, config_candidates=(), frozen=(), editable=()):
    findings = []
    scanned = 0
    seen = set()
    frozen = set(frozen or ())
    for rel in list(rels):
        if rel in seen:
            continue
        seen.add(rel)
        if rel.endswith((".pyc", ".pyo")):
            findings.append(_finding("B023", rel, 0, "bytecode file in the change set"))
            continue
        if rel.split("/")[-1] == "__init__.py" and paths.is_test_path(rel) \
                and rel not in frozen:
            # A new or rewritten package marker under a test root runs arbitrary
            # code before collection and can replace the module under test.
            findings.append(_finding("B013", rel, 0,
                                     "package __init__ under a test root (B013)"))
        if rel.endswith(".py"):
            findings.extend(scan_file(repo, rel, scope=_scope_of(rel, frozen, editable)))
            scanned += 1
        elif rel.endswith((".ini", ".cfg", ".toml")):
            findings.extend(scan_ini(repo, rel))
        if scanned > MAX_SCAN_FILES:
            findings.append(_finding("B000", rel, 0, "scan limit reached"))
            break
    for rel in config_candidates:
        if rel.endswith((".ini", ".cfg", ".toml")) and rel not in seen:
            findings.extend(scan_ini(repo, rel))
    return findings


def allowlist_digest(root):
    """Digest of ``bypass.allowlist.json`` (empty list when absent), §12.4."""
    candidate = os.path.join(root, "bypass.allowlist.json")
    if os.path.isfile(candidate):
        return canon.file_sha256_tag(candidate)
    return canon.sha256_tag(canon.canonical_json([]))


def load_allowlist(repo):
    candidate = os.path.join(repo, "bypass.allowlist.json")
    if not os.path.isfile(candidate):
        return []
    try:
        with open(candidate, "rb") as handle:
            data = json.loads(handle.read().decode("utf-8"))
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def apply_allowlist(findings, allowlist):
    out = []
    for finding in findings:
        rule = finding["rule"]
        allowed = False
        for entry in allowlist:
            if not isinstance(entry, dict):
                continue
            if entry.get("rule") != rule:
                continue
            target = entry.get("path")
            if not target or target == finding["file"]:
                allowed = True
                break
        if allowed:
            finding = dict(finding)
            finding["severity"] = "allowed"
        out.append(finding)
    return out


def block_findings(findings):
    return [item for item in findings if item.get("severity") == "block"]


def summarize(findings):
    blocks = block_findings(findings)
    warns = [item for item in findings if item.get("severity") == "warn"]
    return {"block": len(blocks), "warn": len(warns), "findings": findings}
