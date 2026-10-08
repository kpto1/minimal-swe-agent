# Slugify demo

Implement `slugify(text: str) -> str` in `src/slugify.py`.

Requirements:

- Lowercase the input.
- Treat every run of whitespace, underscores, or hyphens as one hyphen.
- Remove leading and trailing hyphens after normalization.
- An empty input, or an input containing only separators, produces an empty string.
- Preserve all other characters, including Unicode and punctuation.
- Do not change the public function signature.

Examples: `"  Hello__World  " -> "hello-world"`, `"a\tb\nc" -> "a-b-c"`.
The visible tests intentionally do not cover every requirement.
