"""印象插件的核心模块。"""

from .linkage import affection_file, load_affection, relation_for, seed_from_affection
from .store import ImpressionStore, clean_text, merge_tags, parse_tags

__all__ = [
    "ImpressionStore",
    "affection_file",
    "clean_text",
    "load_affection",
    "merge_tags",
    "parse_tags",
    "relation_for",
    "seed_from_affection",
]
