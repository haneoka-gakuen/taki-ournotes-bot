# L3
# Input: Source checkout and reviewed, exact architecture exceptions.
# Output: Nonzero exit for new violations, stale exceptions or invalid policy.
# Pos: Scripts / development and CI gate; see ../docs/ARCHITECTURE.md.
# Effects/Dependencies: Standard-library AST and read-only files; never imports bot code.
"""Ratchet import boundaries without hiding existing debt behind directory ignores."""
from __future__ import annotations

import argparse
import ast
from collections import defaultdict
from dataclasses import dataclass
import importlib.util
import json
from pathlib import Path
import sys

PACKAGE = "ournotes_bot"
NETWORK = ("urllib", "http", "socket", "requests", "aiohttp", "httpx")
APP = PACKAGE + ".application."
CLIENT = PACKAGE + ".ai_client"
LEGACY_CLIENT_TYPES = {
    PACKAGE + ".natural_query.query_agent": {"AIClientError", "AIInvalidResponse", "ModelResponse"},
    APP + "backend": {"AIClientError"},
}
SHARED_HOSTS = {"backend", "backend_bootstrap", "backend_protocol", "delivery_ledger",
                "model_execution", "usage_ledger"}
HARD_RULES = {"deterministic-no-model", "core-no-qq", "pure-contract", "source-foundation",
              "no-bootstrap-backedge", "chat-no-host", "host-no-chat-core"}


def under(name: str, prefix: str) -> bool:
    return name == prefix or name.startswith(prefix + ".")


def pure(name: str) -> bool:
    parts = name.split(".")
    return (under(name, PACKAGE + ".domain")
            or len(parts) >= 3 and parts[1] in {"query", "rendering"}
            and (parts[2] in {"contracts", "pagination"} or parts[-1] == "contracts")
            or name in {PACKAGE + ".sources.json_validation",
                        PACKAGE + ".sources.errors",
                        PACKAGE + ".rendering.support_summary"})


def common_source(name: str) -> bool:
    return any(under(name, PACKAGE + ".sources.haneoka." + leaf)
               for leaf in ("transport", "identity"))


def area(name: str) -> str:
    if not under(name, PACKAGE):
        return "external"
    if pure(name):
        return "pure"
    if common_source(name):
        return "common-source"
    suffix = name[len(PACKAGE) + 1:]
    for prefix in ("sources", "query", "rendering", "natural_query", "platforms", "application", "agent"):
        if under(suffix, prefix):
            return prefix
    return {"data": "catalog", "commands": "query-entry", "structured_query": "query-entry",
            "visuals": "rendering-entry", "main": "bootstrap", "bootstrap": "bootstrap",
            "ai_query": "natural_query", "update_notice": "platforms"}.get(suffix, "support")


def app_module(name: str) -> str:
    return name[len(APP):].partition(".")[0] if name.startswith(APP) else ""


def chat_core(name: str) -> bool:
    """Decision/execution code. Admin routes and service policy are host interfaces."""
    module = app_module(name)
    return (under(name, PACKAGE + ".agent")
            or module.startswith(("chat_", "hermes_")) and module not in {"chat_admin", "chat_jobs"}
            or module in {"proactive_chat", "persona", "song_scope", "site_guide", "site_lookup"})


def personal(name: str) -> bool:
    # domain.chat_images and domain.model_calls are shared value contracts.
    return (chat_core(name) or app_module(name) in {
        "chat_admin", "chat_jobs", "personal_runtime", "model_runtime", "model_admin", "model_config",
        "usage_ledger", "knowledge_service", "story_service", "notice_reports",
    } or any(under(name, PACKAGE + "." + leaf) for leaf in (
        "ai_client", "ai_query", "sources.model_provider", "sources.chat_images", "sources.knowledge_embeddings"
    )))


def query_entry(name: str) -> bool:
    return (name in {PACKAGE, PACKAGE + ".application"} or area(name) in {"query", "query-entry"}
            or under(name, PACKAGE + ".natural_query")
            or app_module(name) in {"query_runtime", "replies", "reply_preparation", "backend_protocol",
                                    "backend", "backend_bootstrap"})


def service_boundary(name: str) -> bool:
    """Public interfaces keep their own internals when called by chat helpers."""
    return not chat_core(name) and (query_entry(name) or personal(name) or app_module(name) in SHARED_HOSTS)


def personal_wiring(module: str, tree: ast.Module) -> dict[ast.stmt, set[tuple[str, str]]]:
    """Only these guarded imports belong to the personal side of a shared root."""
    wiring = {}
    if module == APP + "backend_bootstrap":
        for fn in tree.body:
            if not isinstance(fn, ast.FunctionDef) or fn.name != "_build_backend":
                continue
            for node in ast.walk(fn):
                if isinstance(node, ast.If) and isinstance(node.test, ast.Name) and node.test.id == "query_only":
                    for stmt in node.orelse:
                        wiring[stmt] = {(PACKAGE + ".ai_query", "AIQueryParser"),
                                        (APP + "personal_runtime", "configure_personal")}
    elif module == APP + "backend":
        # Registered route handlers are lazy. Importing their services at file
        # scope or during construction would also affect the pure query app.
        handlers = {"proactive_limits": ("chat_jobs", "ServiceError"),
                    "chat_observation": ("chat_jobs", "ServiceError"),
                    "chat_status": ("chat_admin", "status")}
        for fn in ast.walk(tree):
            if isinstance(fn, ast.AsyncFunctionDef) and fn.name in handlers:
                service, symbol = handlers[fn.name]
                for stmt in fn.body:
                    wiring[stmt] = {(APP + service, symbol)}
    return wiring


@dataclass(frozen=True, order=True)
class Edge:
    source: str
    target: str
    symbol: str = ""
    personal_only: bool = False


@dataclass(frozen=True, order=True)
class Violation:
    rule: str
    source: str
    target: str
    symbol: str = ""


def reachable(edges: set[Edge], entry) -> set[str]:
    """Follow helpers, including parent package initializers and lazy imports."""
    imports = defaultdict(set)
    for edge in edges:
        if under(edge.target, PACKAGE) and not edge.personal_only:
            imports[edge.source].add(edge.target)
    reached = {e.source for e in edges if entry(e.source)}
    todo = list(reached)
    while todo:
        module = todo.pop()
        if module != PACKAGE:
            imports[module].add(module.rpartition(".")[0])
        for target in imports[module] - reached:
            if personal(target):
                continue
            reached.add(target)
            todo.append(target)
    return reached


def scoped_references(tree, bindings):
    """Resolve imports per lexical scope, including globals imported after a def."""
    functions = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)

    def scope(body, aliases, methods=None):
        deferred = [] if methods is None else methods

        def visit(node):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                aliases.update(bindings[node])
            elif isinstance(node, (ast.GeneratorExp, ast.ListComp, ast.SetComp, ast.DictComp)):
                # A comprehension's loop variables must not shadow outer imports afterwards.
                values = [node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]
                local = []
                for gen in node.generators:
                    local.extend([gen.iter, gen.target, *gen.ifs])
                yield from scope(local + values, aliases.copy())
            elif isinstance(node, ast.Assign):
                yield from visit(node.value)
                for target in node.targets:
                    yield from visit(target)
            elif isinstance(node, functions):
                # Defaults, decorators and annotations run in the defining scope.
                for child in ast.iter_child_nodes(node):
                    if not isinstance(child, ast.stmt) and child is not node.body:
                        yield from visit(child)
                if not isinstance(node, ast.Lambda):
                    aliases.pop(node.name, None)
                deferred.append(node)
            elif isinstance(node, ast.ClassDef):
                for child in ast.iter_child_nodes(node):
                    if not isinstance(child, ast.stmt):
                        yield from visit(child)
                # Class statements run now. Methods share the enclosing function
                # or module's deferred queue, including its later imports.
                yield from scope(node.body, aliases.copy(), deferred)
                aliases.pop(node.name, None)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                aliases.pop(node.id, None)
            else:
                if isinstance(node, (ast.Attribute, ast.Call)):
                    yield node, aliases
                for child in ast.iter_child_nodes(node):
                    yield from visit(child)

        for stmt in body:
            yield from visit(stmt)
        if methods is not None:
            return
        for fn in deferred:
            local = aliases.copy()
            for arg in ast.iter_child_nodes(fn.args):
                if isinstance(arg, ast.arg):
                    local.pop(arg.arg, None)
            yield from scope([fn.body] if isinstance(fn, ast.Lambda) else fn.body, local)

    yield from scope(tree.body, {})


def dotted_name(node, aliases):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return ""
    return ".".join([aliases.get(node.id, node.id), *reversed(parts)])


def collect(source_root: Path) -> tuple[set[Edge], dict[Edge, int]]:
    """Include lazy/type-only imports and statically named dynamic imports."""
    files = {}
    for path in sorted((source_root / PACKAGE).rglob("*.py")):
        parts = list(path.relative_to(source_root).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        files[".".join(parts)] = path
    if not files:
        raise ValueError("missing Python source package")
    edges, lines = set(), {}
    for module, path in files.items():
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        wiring = personal_wiring(module, tree)
        package = module if path.name == "__init__.py" else module.rpartition(".")[0]
        bindings = defaultdict(dict)

        def add(target, symbol, node, personal_only=False):
            edge = Edge(module, target, symbol, personal_only)
            edges.add(edge)
            lines.setdefault(edge, node.lineno)

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    add(alias.name, "", node)
                    root = alias.name.partition(".")[0]
                    bindings[node][alias.asname or root] = alias.name if alias.asname else root
            elif isinstance(node, ast.ImportFrom):
                target = (importlib.util.resolve_name("." * node.level + (node.module or ""), package)
                          if node.level else node.module or "")
                for alias in node.names:
                    candidate = target + "." + alias.name
                    bindings[node][alias.asname or alias.name] = candidate
                    if candidate in files:
                        add(candidate, "", node)
                    else:
                        # Distinguish the legacy DTO/error imports from
                        # importing the client module itself or a new symbol.
                        if target == CLIENT and alias.name in LEGACY_CLIENT_TYPES.get(module, ()):
                            add(target, alias.name, node)
                        else:
                            add(target, "", node, (target, alias.name) in wiring.get(node, ()))
                        if alias.name.startswith("_"):
                            add(target, alias.name, node)
        for node, aliases in scoped_references(tree, bindings):
            if isinstance(node, ast.Attribute):
                if node.attr.startswith("_") and not node.attr.startswith("__"):
                    target = dotted_name(node.value, aliases)
                    if target in files:
                        add(target, node.attr, node)
            if isinstance(node, ast.Call):
                resolved = dotted_name(node.func, aliases)
                if resolved in {"importlib.import_module", "__import__", "builtins.__import__"}:
                    if resolved != "importlib.import_module" and (len(node.args) > 3 or node.keywords):
                        # fromlist and level can load modules beyond the literal name.
                        add("<dynamic-import>", "", node)
                    if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                        target = node.args[0].value
                        if target.startswith("."):
                            if len(node.args) < 2 or not isinstance(node.args[1], ast.Constant) or not isinstance(node.args[1].value, str):
                                add("<dynamic-import>", "", node)
                                continue
                            target = importlib.util.resolve_name(target, node.args[1].value)
                        add(target, "", node)
                    else:
                        add("<dynamic-import>", "", node)
                elif resolved == "getattr" and len(node.args) >= 2:
                    value, attr = node.args[:2]
                    target = dotted_name(value, aliases)
                    if target in files and isinstance(attr, ast.Constant) and isinstance(attr.value, str) and attr.value.startswith("_"):
                        add(target, attr.value, node)
    return edges, lines


def violations(edges: set[Edge]) -> set[Violation]:
    result = set()
    queries = reachable(edges, query_entry)
    chat = reachable(edges, chat_core)
    hosts = reachable(edges, lambda name: app_module(name) in SHARED_HOSTS)
    for edge in edges:
        source, target = area(edge.source), area(edge.target)

        def fail(rule):
            result.add(Violation(rule, edge.source, edge.target,
                                 edge.symbol if rule in {"private-boundary", "query-client-type"} else ""))

        if edge.target == "<dynamic-import>":
            fail("dynamic-import")
        if source not in {"platforms", "bootstrap"} and (under(edge.target, "botpy") or target == "platforms"):
            fail("core-no-qq")
        if source not in {"platforms", "bootstrap"} and target == "bootstrap":
            fail("no-bootstrap-backedge")
        if (source != "bootstrap" and edge.source != APP + "recovery_entry"
                and (under(edge.target, APP + "backend_bootstrap") or under(edge.target, APP + "recovery_entry"))):
            fail("no-bootstrap-backedge")
        if source == "pure" and (under(edge.target, PACKAGE) and target != "pure"
                                 or not under(edge.target, PACKAGE)
                                 and edge.target.split(".")[0] not in sys.stdlib_module_names
                                 or any(under(edge.target, prefix) for prefix in NETWORK)):
            fail("pure-contract")
        if source == "common-source" and under(edge.target, PACKAGE) and target not in {"common-source", "pure"}:
            fail("source-foundation")
        if source == "sources" and (target not in {"sources", "common-source", "pure", "external", "support"}
                                    or target == "support" and edge.target != PACKAGE + ".config"):
            fail("source-direction")
        src, dst = app_module(edge.source), app_module(edge.target)
        legacy_type = edge.target == CLIENT and edge.symbol in LEGACY_CLIENT_TYPES.get(edge.source, ())
        if legacy_type:
            fail("query-client-type")
        elif edge.source in queries and not edge.personal_only and personal(edge.target):
            fail("deterministic-no-model")
        if edge.source in chat and not legacy_type and (dst in {
            "backend", "backend_bootstrap", "personal_runtime", "model_runtime", "model_admin", "model_config",
            "usage_ledger", "delivery_ledger", "model_execution", "chat_admin", "admin", "operations",
        } or under(edge.target, CLIENT) or under(edge.target, PACKAGE + ".ai_query")
                or under(edge.target, PACKAGE + ".sources.model_provider")):
            fail("chat-no-host")
        if edge.source in hosts and not legacy_type and not edge.personal_only and personal(edge.target):
            fail("host-no-chat-core")
        if source in {"query", "query-entry"} and (target in {"rendering", "rendering-entry", "natural_query", "sources"}
                                                   or source == "query" and target == "query-entry"
                                                   or target == "common-source"
                                                   or any(under(edge.target, prefix) for prefix in NETWORK)):
            fail("query-direction")
        if source in {"rendering", "rendering-entry"} and target in {"sources", "common-source", "query", "query-entry", "natural_query"}:
            fail("rendering-direction")
        # Sibling implementations are part of the same subsystem. Haneoka's
        # concrete transport borrowing and legacy facade borrowing are debt.
        cross = source != target or source in {"sources", "query-entry"} and edge.source != edge.target
        if source == target == "application":
            helper_to_service = (src != dst and edge.source in chat and not service_boundary(edge.source)
                                 and service_boundary(edge.target))
            cross = (chat_core(edge.source) != chat_core(edge.target) or helper_to_service
                     or (src == "chat_jobs") != (dst == "chat_jobs")
                     or (src == "model_runtime") != (dst == "model_runtime"))
        if edge.symbol.startswith("_") and cross and under(edge.target, PACKAGE):
            fail("private-boundary")
    return result


def load_exceptions(path: Path) -> set[Violation]:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate policy key: " + key)
            result[key] = value
        return result

    payload = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    if not isinstance(payload, dict):
        raise ValueError("policy must be a JSON object")
    if set(payload) != {"schema", "debts", "exceptions"} or payload["schema"] != 1:
        raise ValueError("invalid architecture policy schema")
    if not isinstance(payload["debts"], dict) or not isinstance(payload["exceptions"], list):
        raise ValueError("invalid debt or exception collection")
    result = set()
    for debt in payload["debts"].values():
        if not isinstance(debt, dict) or set(debt) != {"reason", "owner", "remove_when"} or any(not isinstance(v, str) or not v.strip() for v in debt.values()):
            raise ValueError("each debt requires reason, owner and removal condition")
    used = set()
    for row in payload["exceptions"]:
        if not isinstance(row, list) or len(row) != 5 or any(not isinstance(value, str) for value in row):
            raise ValueError("each exception requires an exact edge, reason, owner and removal condition")
        rule, source, target, symbol, debt = row
        if not all((rule.strip(), source.strip(), target.strip())) or debt not in payload["debts"]:
            raise ValueError("invalid exception edge or debt reference")
        used.add(debt)
        if any(char in value for value in (source, target, symbol) for char in "*?[]"):
            raise ValueError("wildcard exceptions are forbidden")
        if rule in HARD_RULES:
            raise ValueError("hard boundary cannot be excepted: " + rule)
        violation = Violation(rule, PACKAGE + "." + source, PACKAGE + "." + target, symbol)
        if violation in result:
            raise ValueError("duplicate architecture exception")
        result.add(violation)
    if used != set(payload["debts"]):
        raise ValueError("remove unused debt metadata")
    return result


def check(root: Path) -> tuple[set[Violation], set[Violation], dict[Edge, int]]:
    edges, lines = collect(root / "src")
    actual = violations(edges)
    allowed = load_exceptions(root / "architecture_exceptions.json")
    return actual - allowed, allowed - actual, lines


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    try:
        new, stale, lines = check(args.root)
    except (ValueError, SyntaxError, OSError) as exc:
        print("Architecture policy error:", exc)
        return 1
    for item in sorted(new):
        suffix = "." + item.symbol if item.symbol else ""
        line = lines.get(Edge(item.source, item.target, item.symbol), "?")
        print(f"NEW {item.rule}: {item.source}:{line} -> {item.target}{suffix}")
    for item in sorted(stale):
        print(f"STALE remove exception: {item.rule}: {item.source} -> {item.target} {item.symbol}")
    if new or stale:
        return 1
    print("Architecture boundaries OK; exact legacy exceptions remain visible.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
