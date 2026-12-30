"""印象插件的核心模块。"""

from .bootstrap import (
    bootstrap_impressions,
    build_profile_prompt,
    clean_message_snippet,
    extract_message_text,
    fallback_profile,
    find_db_path,
    parse_profile_response,
    read_marker,
    scan_recent_history,
)
from .linkage import affection_file, load_affection, relation_for, seed_from_affection
from .store import ImpressionStore, clean_text, merge_tags, parse_tags

__all__ = [
    "ImpressionStore",
    "affection_file",
    "bootstrap_impressions",
    "build_profile_prompt",
    "clean_message_snippet",
    "clean_text",
    "extract_message_text",
    "fallback_profile",
    "find_db_path",
    "load_affection",
    "merge_tags",
    "parse_profile_response",
    "parse_tags",
    "read_marker",
    "relation_for",
    "scan_recent_history",
    "seed_from_affection",
]
