"""手动需求输入 Provider。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional



class ManualProvider:
    def build_spec(
        self,
        *,
        title: str,
        description: str,
        source_key: Optional[str] = None,
        acceptance_criteria: Optional[List[str]] = None,
        comments: Optional[List[str]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        meta = {"source_type": "manual"}
        if metadata:
            meta.update(metadata)
        return {
            "source_type": "manual",
            "source_key": source_key,
            "title": title,
            "description": description,
            "acceptance_criteria": acceptance_criteria or [],
            "comments": comments or [],
            "metadata": meta,
        }
