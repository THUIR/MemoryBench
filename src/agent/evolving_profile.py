"""Evolving Profile (EP) local-first AI memory agent for THUIR/MemoryBench.

Connects to a local Evolving Profile memory engine (default: http://127.0.0.1:12088)
over HTTP using only the Python standard library (`urllib.request`), combining
multi-facet recall with chronological `read_source` document readback.

Project: https://github.com/ccygod/evolving-profile
"""
from __future__ import annotations

import collections
import hashlib
import json
import os
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Literal, Optional, Union

from pydantic import BaseModel, Field

from src.agent.base_agent import BaseAgent
from src.llms import LlmFactory


MEMORY_PROMPT_EN = (
    "You are a helpful assistant with access to the user's long-term memory.\n"
    "Below are relevant chronological source sessions and distilled memory facts "
    "retrieved from Evolving Profile. When facts evolve over time, prefer the "
    "most recent statement.\n\n"
    "<retrieved_memory>\n{memories}\n</retrieved_memory>\n\n"
    "User message:\n{query}"
)

MEMORY_PROMPT_ZH = (
    "你是一个拥有长期记忆能力的智能助手。\n"
    "以下是从 Evolving Profile 检索到的按时间排序的原始会话片段与提炼记忆事实。"
    "如果偏好或状态随时间发生变化，请以最新记录为准。\n\n"
    "<retrieved_memory>\n{memories}\n</retrieved_memory>\n\n"
    "用户消息：\n{query}"
)


class EvolvingProfileAgentConfig(BaseModel):
    llm_provider: str = Field(
        default="openai",
        description="LLM provider to use (e.g., openai, vllm, anthropic).",
    )
    llm_config: dict = Field(
        default_factory=dict,
        description="LLM configuration (model, url, api_key, etc.).",
    )
    api_url: str = Field(
        default_factory=lambda: os.environ.get("EVOLVING_PROFILE_BASE_URL", "http://127.0.0.1:12088"),
        description="Base URL of the local Evolving Profile Memory API.",
    )
    bank_prefix: str = Field(
        default="thuir-mb-ep",
        description="Prefix for isolated per-run Evolving Profile memory banks.",
    )
    recall_budget: Literal["low", "mid", "high"] = Field(
        default="high",
        description="EP recall budget level (low / mid / high).",
    )
    retrieve_k: int = Field(
        default=10,
        description="Default number of memory items to retrieve.",
    )
    max_context_chars: int = Field(
        default=32000,
        description="Maximum character budget for injected memory context.",
    )
    memory_cache_dir: str = Field(
        default="./evolving_profile_cache",
        description="Cache directory path (used to derive a deterministic isolated bank_id).",
    )


class EvolvingProfileAgent(BaseAgent):
    def __init__(self, config: EvolvingProfileAgentConfig):
        self.config = config
        self.api_url = (
            os.environ.get("EVOLVING_PROFILE_BASE_URL") or config.api_url or "http://127.0.0.1:12088"
        ).rstrip("/")
        self.bank_id = self._derive_bank_id(config.bank_prefix, config.memory_cache_dir)
        self._doc_order: Dict[str, int] = {}
        self._doc_counter = 0
        self.llm = LlmFactory.create(config.llm_provider, config.llm_config)

    @staticmethod
    def _derive_bank_id(prefix: str, cache_dir: str) -> str:
        digest = hashlib.sha1(os.path.abspath(cache_dir or "default").encode("utf-8")).hexdigest()[:12]
        safe_prefix = "".join(c if c.isalnum() or c in "-_" else "-" for c in (prefix or "thuir-mb-ep")).strip("-")
        return f"{safe_prefix or 'thuir-mb-ep'}-{digest}"

    def _bank_base(self) -> str:
        return f"{self.api_url}/v1/default/banks/{urllib.parse.quote(self.bank_id, safe='')}"

    @staticmethod
    def _http_json(
        method: str,
        url: str,
        payload: Optional[Dict[str, Any]] = None,
        timeout: float = 180.0,
    ) -> Dict[str, Any]:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"},
            method=method,
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw.strip() else {}

    def _read_source(self, document_id: str) -> str:
        encoded = urllib.parse.quote(document_id, safe="")
        try:
            resp = self._http_json("GET", f"{self._bank_base()}/documents/{encoded}", timeout=30.0)
            return str(resp.get("original_text") or resp.get("content") or resp.get("text") or "").strip()
        except Exception:
            return ""

    def add_conversation_to_memory(
        self,
        messages: List[Dict[str, str]],
        conversation_idx: Union[int, str] = 0,
        timestamp: Optional[str] = None,
    ) -> None:
        if not messages:
            return
        lines: List[str] = [f"[Conversation {conversation_idx}]"]
        for msg in messages:
            role = str(msg.get("role") or "user").strip()
            if role == "system":
                continue
            content = str(msg.get("content") or "").strip()
            if content:
                lines.append(f"{role}: {content}")
        if len(lines) <= 1:
            return

        self._doc_counter += 1
        doc_id = f"conv-{conversation_idx}-{self._doc_counter}"
        item: Dict[str, Any] = {
            "content": "\n".join(lines),
            "document_id": doc_id,
            "context": f"MemoryBench conversation {conversation_idx}",
        }
        if timestamp:
            item["timestamp"] = timestamp

        self._http_json(
            "POST",
            f"{self._bank_base()}/memories",
            {"items": [item], "async": False},
            timeout=240.0,
        )
        self._doc_order[doc_id] = self._doc_counter

    def retrieve_memory(self, query: str, k: Optional[int] = None) -> List[str]:
        top_k = int(k or self.config.retrieve_k or 10)
        facets = [
            query,
            f"user preferences, updates, and supporting facts for: {query[:180]}",
        ]
        seen_ids: set[str] = set()
        recalled: List[Dict[str, Any]] = []
        doc_scores: Dict[str, float] = collections.defaultdict(float)

        for f_idx, fq in enumerate(facets):
            resp = self._http_json(
                "POST",
                f"{self._bank_base()}/memories/recall",
                {
                    "query": fq,
                    "budget": self.config.recall_budget,
                    "max_tokens": 6000,
                },
                timeout=90.0,
            )
            weight = 1.5 if f_idx == 0 else 1.0
            for rank, item in enumerate(resp.get("results") or []):
                rid = str(item.get("id") or f"{f_idx}:{rank}")
                if rid not in seen_ids:
                    seen_ids.add(rid)
                    recalled.append(item)
                did = str(item.get("document_id") or item.get("source_document_id") or "")
                if did:
                    doc_scores[did] += weight / (rank + 1.0)

        results: List[str] = []
        trace_records: List[Dict[str, Any]] = []
        total_chars = 0

        top_docs = [
            did for did, _ in sorted(doc_scores.items(), key=lambda x: -x[1])[: max(1, min(top_k, 6))]
        ]
        top_docs.sort(key=lambda d: self._doc_order.get(d, 0))
        for did in top_docs:
            text = self._read_source(did)
            if text and total_chars + len(text) <= self.config.max_context_chars:
                results.append(text)
                trace_records.append({"source": "read_source", "document_id": did, "score": round(doc_scores[did], 4)})
                total_chars += len(text)

        for item in recalled:
            if len(results) >= top_k:
                break
            text = str(item.get("text") or "").strip()
            if text and total_chars + len(text) <= self.config.max_context_chars:
                results.append(text)
                trace_records.append(
                    {
                        "source": "recall",
                        "id": str(item.get("id") or ""),
                        "document_id": item.get("document_id"),
                        "score": item.get("score"),
                    }
                )
                total_chars += len(text)

        self.set_last_memory_trace(trace_records)
        return results

    def generate_response(
        self,
        messages: List[Dict[str, str]],
        lang: Literal["zh", "en"] = "en",
        retrieve_k: Optional[int] = None,
        **kwargs,
    ) -> str:
        if not messages:
            return ""
        query = str(messages[-1].get("content") or "")
        memories = self.retrieve_memory(query=query, k=retrieve_k)
        updated_messages = [dict(m) for m in messages]
        if memories:
            template = MEMORY_PROMPT_ZH if lang == "zh" else MEMORY_PROMPT_EN
            updated_messages[-1]["content"] = template.format(
                memories="\n\n---\n\n".join(memories),
                query=query,
            )
        return self.llm.generate_response(messages=updated_messages, **kwargs)

    def save_memories(self) -> None:
        pass

    def load_memories(self) -> None:
        pass

    def clear_all_memories(self) -> None:
        try:
            self._http_json("DELETE", self._bank_base(), timeout=60.0)
        except Exception:
            pass
        self._doc_order.clear()
        self._doc_counter = 0
