"""Text types for the tables a sentence builds.

A story domain knows what its tables hold: an edtech ``courses.title`` is a
course title, a travel ``hotels.name`` is a hotel's name and its
``reviews.body`` is a review of a stay. The sentence path stamps these types
on the schema it builds, so the text reads as written for that table.

Only sentence-built schemas carry them. A dict or YAML schema gets one of
these types only by declaring it.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import Mapping, Optional

#: ``(domain, table, column)`` to the text type that column holds.
STORY_TEXT_TYPES: Mapping[tuple[str, str, str], str] = MappingProxyType({
    ("edtech", "courses", "title"): "course_title",
    ("streaming", "content", "title"): "show_title",
    ("travel", "hotels", "name"): "lodging_name",
    ("travel", "reviews", "body"): "lodging_review",
    ("travel", "reviews", "title"): "lodging_review_title",
    ("social", "comments", "body"): "social_comment",
    ("social", "comments", "content"): "social_comment",
})


def story_text_type(domain: Optional[str], table: str, column: str) -> Optional[str]:
    """The text type ``domain`` gives ``table.column``, or None when it gives none."""
    if domain is None:
        return None
    return STORY_TEXT_TYPES.get((domain, table.lower(), column.lower()))
