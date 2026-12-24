"""M17-C8 / AC-17C-7 — the AI gate: no language-model SDK or model call enters PE without a registered feature that
passed the guardrail conformance suite (untrusted output, tenant-scoped retrieval, no secrets in prompts, tool
allow-lists bound to the caller's own permissions, no authority or money effect without deterministic approval).

    AIG-1  today: no AI SDK in any requirements / constraints / pyproject / package.json, and no model call in code
    AIG-2  the gate is not blind: a planted SDK dependency and a planted model call are both caught
"""
from __future__ import annotations

import re
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SDK = re.compile(r"(?im)^\s*[\"']?(openai|anthropic|google-generativeai|google-genai|langchain[\w-]*|llama[-_]index|"
                 r"llama-cpp-python|transformers|torch|tensorflow|cohere|mistralai|ollama|vllm|sentence-transformers|"
                 r"@anthropic-ai/sdk|@google/generative-ai|@ai-sdk/[\w-]+|ai)[\"']?\s*[=<>~:!]")
CALL = re.compile(r"\bimport (openai|anthropic)\b|\bfrom (openai|anthropic|langchain\w*) import\b|"
                  r"chat\.completions\.create|\.messages\.create\(|generateContent\(")
SKIP = ("node_modules", ".ci-work", ".git", "docs", "__pycache__")


def _files(root: Path, patterns: tuple[str, ...]):
    for pat in patterns:
        for p in root.rglob(pat):
            if not any(part in SKIP for part in p.relative_to(root).parts):
                yield p


def scan(root: Path = REPO) -> list[str]:
    hits = []
    for p in _files(root, ("requirements*.txt", "constraints*.txt", "pyproject.toml", "package.json")):
        text = p.read_text(encoding="utf-8", errors="replace")
        if p.name == "package.json":
            text = "\n".join(f"{m.group(1)}:" for m in re.finditer(r'"([@\w/.-]+)"\s*:\s*"[\^~<>=]?\d', text))
        for m in SDK.finditer(text):
            hits.append(f"{p.relative_to(root)}: dependency {m.group(1)}")
    for p in _files(root, ("*.py", "*.ts", "*.tsx")):
        if p.name in ("test_ai_gate.py", "test_architecture.py"):
            continue                       # the gates' own NEGATIVE FIXTURES plant these on purpose
        for m in CALL.finditer(p.read_text(encoding="utf-8", errors="replace")):
            hits.append(f"{p.relative_to(root)}: model call {m.group(0)}")
    return hits


def registered() -> list[dict]:
    return tomllib.loads((Path(__file__).with_name("features.toml")).read_text()).get("feature", [])


def test_aig1_no_ai_feature_enters_without_its_conformance_record():
    hits = scan()
    features = registered()
    for f in features:   # (follow-up 2026-12-23) a registration names the runtime and its conformance evidence
        assert f.get("runtime") == "ops.ai_guardrails.runtime" and f.get("conformance_evidence"), f.get("name")
    allowed = {h for f in features for h in f.get("covers", [])}
    assert [h for h in hits if h not in allowed] == []


def test_aig2_the_gate_catches_a_planted_dependency_and_call(tmp_path):
    (tmp_path / "svc").mkdir()
    (tmp_path / "svc" / "requirements.txt").write_text("fastapi==0.1\nopenai>=1.0\n")
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "package.json").write_text('{"dependencies": {"react": "^18.0.0", "@anthropic-ai/sdk": "^0.30.0"}}')
    (tmp_path / "svc" / "bot.py").write_text("from openai import OpenAI\nr = client.chat.completions.create(model='x')\n")
    hits = scan(tmp_path)
    assert any("dependency openai" in h for h in hits) and any("@anthropic-ai/sdk" in h for h in hits)
    assert sum("model call" in h for h in hits) == 2
