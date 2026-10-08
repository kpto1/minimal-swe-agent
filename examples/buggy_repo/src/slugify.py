"""Convert a title to a lowercase slug while preserving other characters."""


def slugify(text: str) -> str:
    return text.lower().replace(" ", "-")
