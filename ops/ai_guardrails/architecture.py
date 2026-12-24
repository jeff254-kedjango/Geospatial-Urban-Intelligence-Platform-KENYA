"""M17 closure (2026-12-24, assignment §8; AC-17C-7) — the ARCHITECTURAL AI gate.

The mandatory execution path of any AI feature in PE is

    verified session → Context (actor + tenant from the session, never from the model) → the model call through a
    REGISTERED provider adapter → ToolCall (untrusted data) → Guardrail.execute (default deny, registered tools only,
    the platform's own permission check at execution, digest-bound single-use human approval for risky classes,
    budgets, suspension) → the tool's handler → audit (redacted) → result to the person

and this gate proves, from the PARSED source (Python AST — not text search), that nothing in the repository leaves it:

    AIA-1 provider        a provider SDK is imported, or a provider API host is used as a string constant, outside a
                          REGISTERED adapter module (features.toml ``adapter``)
    AIA-2 tool-outside    a ToolSpec is constructed outside ops/ai_guardrails and the REGISTERED tool modules
    AIA-3 direct-handler  a tool's handler (``.run`` / ``.authorize`` of a ToolSpec) is called outside the runtime
    AIA-4 authority       a ToolSpec declares an authority-bearing argument (actor / tenant / role …) or the
                          AUTHORITY risk class — authority never comes from model output
    AIA-5 approval-bypass an approval record is created (AiToolApproval / INSERT INTO ai_tool_approvals) outside the
                          approval store, or Guardrail internals (``_approvals`` / ``_tools``) are reached from outside
    AIA-6 tenant-bypass   a Context is constructed outside the session-binding modules, or with a literal tenant /
                          actor (a constant is never the verified caller)
    AIA-7 unregistered    a ToolSpec's name is not listed by a registered feature

Today no AI feature exists (features.toml is empty): the real tree must scan with 0 findings, and every rule is proven
to fire by a negative fixture (ops/ai_guardrails/test_architecture.py). Nothing here claims a live integration.
"""
from __future__ import annotations

import ast
import dataclasses
import tomllib
from pathlib import Path
from typing import Iterable, Optional

REPO = Path(__file__).resolve().parents[2]
RUNTIME_PACKAGE = "ops/ai_guardrails/"
APPROVAL_STORE = "weespas/services/ai_guardrail_store.py"
SKIP_PARTS = {"node_modules", ".ci-work", ".git", "__pycache__", ".venv", "venv", "dist", "build"}
PROVIDER_MODULES = {"openai", "anthropic", "google.generativeai", "google.genai", "langchain", "langchain_core",
                    "langchain_openai", "langchain_anthropic", "llama_index", "llama_cpp", "cohere", "mistralai",
                    "ollama", "vllm", "transformers", "litellm", "groq", "together", "replicate", "vertexai"}
PROVIDER_HOSTS = ("api.openai.com", "api.anthropic.com", "generativelanguage.googleapis.com", "api.mistral.ai",
                  "api.cohere.ai", "api.cohere.com", "api.groq.com", "api.together.xyz", "openrouter.ai",
                  "aiplatform.googleapis.com", "api.replicate.com")
AUTHORITY_ARGS = {"actor", "user", "user_id", "subject", "sub", "tenant", "tenant_id", "business_id_override", "role",
                  "roles", "permission", "permissions", "approved", "approval", "approver", "is_admin", "scope"}


@dataclasses.dataclass(frozen=True)
class Finding:
    rule: str
    path: str
    line: int
    detail: str

    def __str__(self) -> str:
        return f"{self.rule} {self.path}:{self.line} {self.detail}"


@dataclasses.dataclass
class Registry:
    adapters: set
    tool_modules: set
    context_modules: set
    tools: set

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "Registry":
        p = path or Path(__file__).with_name("features.toml")
        doc = tomllib.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
        feats = doc.get("feature", [])
        return cls(adapters={a for f in feats for a in f.get("adapters", [])},
                   tool_modules={m for f in feats for m in f.get("tool_modules", [])},
                   context_modules=set(doc.get("context_modules", [])) | {m for f in feats
                                                                       for m in f.get("context_modules", [])},
                   tools={t for f in feats for t in f.get("tools", [])})


def _files(root: Path) -> Iterable[Path]:
    for p in root.rglob("*.py"):
        rel = p.relative_to(root)
        if SKIP_PARTS & set(rel.parts):
            continue
        yield p


def _name(node) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _kw(call: ast.Call, name: str, pos: Optional[int] = None):
    for k in call.keywords:
        if k.arg == name:
            return k.value
    if pos is not None and len(call.args) > pos:
        return call.args[pos]
    return None


def _strings(node) -> list[str]:
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return [e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
    return []


def _is_test(rel: str) -> bool:
    parts = rel.split("/")
    return "tests" in parts or parts[-1].startswith("test_") or parts[-1] == "conftest.py"


def scan(root: Path = REPO, registry: Optional[Registry] = None, *, include_tests: bool = False) -> list[Finding]:
    reg = registry or Registry.load()
    out: list[Finding] = []
    for p in _files(root):
        rel = p.relative_to(root).as_posix()
        if _is_test(rel) and not include_tests:
            continue                                     # tests exercise the runtime directly, by design
        try:
            tree = ast.parse(p.read_text(encoding="utf-8", errors="replace"), filename=rel)
        except SyntaxError:
            continue
        in_runtime = rel.startswith(RUNTIME_PACKAGE)
        if rel.startswith(RUNTIME_PACKAGE) and rel.endswith("architecture.py"):
            continue                                     # this gate names the providers it looks for
        for node in ast.walk(tree):
            # AIA-1: provider SDK imports and provider hosts
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                mods = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
                for m in mods:
                    if any(m == pm or m.startswith(pm + ".") for pm in PROVIDER_MODULES) and rel not in reg.adapters:
                        out.append(Finding("AIA-1", rel, node.lineno, f"provider SDK {m} outside a registered adapter"))
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                if any(h in node.value for h in PROVIDER_HOSTS) and rel not in reg.adapters:
                    out.append(Finding("AIA-1", rel, node.lineno, "provider API host outside a registered adapter"))
            elif isinstance(node, ast.Call):
                fn = _name(node.func)
                if fn == "ToolSpec":
                    if not in_runtime and rel not in reg.tool_modules:
                        out.append(Finding("AIA-2", rel, node.lineno, "ToolSpec outside the runtime / registered "
                                                                      "tool modules"))
                    args = set(_strings(_kw(node, "fields", 2)))
                    bad = sorted(a for a in args if a.lower() in AUTHORITY_ARGS)
                    if bad:
                        out.append(Finding("AIA-4", rel, node.lineno, f"authority-bearing argument(s) {bad}"))
                    risk = _kw(node, "risk", 1)
                    if (isinstance(risk, ast.Constant) and risk.value == "authority") or _name(risk) == "AUTHORITY":
                        out.append(Finding("AIA-4", rel, node.lineno, "the AUTHORITY risk class is never an AI tool"))
                    name = _kw(node, "name", 0)
                    if isinstance(name, ast.Constant) and isinstance(name.value, str) and not in_runtime \
                            and name.value not in reg.tools:
                        out.append(Finding("AIA-7", rel, node.lineno, f"tool {name.value!r} is not registered"))
                elif fn in ("run", "authorize") and isinstance(node.func, ast.Attribute) and not in_runtime:
                    target = node.func.value
                    tgt = _name(target)
                    if tgt in ("spec", "tool", "tool_spec") or (isinstance(target, ast.Subscript)
                                                                 and _name(target.value) in ("_tools", "tools")):
                        out.append(Finding("AIA-3", rel, node.lineno, f"a tool's .{fn}() called outside "
                                                                      "Guardrail.execute"))
                elif fn == "AiToolApproval" and rel != APPROVAL_STORE and not in_runtime:
                    out.append(Finding("AIA-5", rel, node.lineno, "an approval record created outside the store"))
                elif fn == "Context" and not in_runtime:
                    imported = any(isinstance(n, ast.ImportFrom) and (n.module or "").endswith("ai_guardrails.runtime")
                                   and any(a.name == "Context" for a in n.names) for n in ast.walk(tree))
                    if imported:
                        if rel not in reg.context_modules and rel != APPROVAL_STORE:
                            out.append(Finding("AIA-6", rel, node.lineno, "a Context built outside the session-"
                                                                          "binding modules"))
                        for field in ("actor", "tenant"):
                            v = _kw(node, field, 0 if field == "actor" else 1)
                            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                                out.append(Finding("AIA-6", rel, node.lineno, f"a literal {field} — never the "
                                                                              "verified caller"))
            elif isinstance(node, ast.Attribute) and node.attr in ("_approvals", "_tools") and not in_runtime \
                    and not (isinstance(node.value, ast.Name) and node.value.id == "self"):
                out.append(Finding("AIA-5", rel, node.lineno, f"Guardrail internals .{node.attr} reached"))
        if not in_runtime and rel != APPROVAL_STORE:
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and \
                        "insert into ai_tool_approvals" in node.value.lower():
                    out.append(Finding("AIA-5", rel, node.lineno, "an approval row written outside the store"))
    return sorted(set(out), key=lambda f: (f.rule, f.path, f.line))


def main() -> int:
    hits = scan()
    for h in hits:
        print(h)
    print(f"{len(hits)} finding(s)")
    return 1 if hits else 0


if __name__ == "__main__":
    raise SystemExit(main())
