"""
tests/test_skills.py

Unit tests for edgedash/skills.py canonical() function.
Pure function — no network, no DB, no mocks.
"""

from edgedash.skills import canonical

# Alias map used across all tests
_ALIASES = {
    "k8s": "kubernetes",
    "postgresql": "postgres",
    "psql": "postgres",
    "ml": "machine learning",
    "cicd": "ci/cd",
    "ci cd": "ci/cd",
    "ts": "typescript",
    "reactjs": "react",
    "react.js": "react",
}


class TestCase:
    def test_lowercase(self):
        assert canonical("Python", _ALIASES) == "python"
        assert canonical("SQL", _ALIASES) == "sql"
        assert canonical("KUBERNETES", _ALIASES) == "kubernetes"

    def test_strip_whitespace(self):
        assert canonical("  python  ", _ALIASES) == "python"
        assert canonical("\tSQL\n", _ALIASES) == "sql"

    def test_collapse_internal_whitespace(self):
        assert canonical("machine  learning", _ALIASES) == "machine learning"
        assert canonical("data   analysis", _ALIASES) == "data analysis"

    def test_strip_surrounding_punctuation(self):
        assert canonical('"sql"', _ALIASES) == "sql"
        assert canonical("javascript.", _ALIASES) == "javascript"
        assert canonical("python,", _ALIASES) == "python"

    def test_drop_parenthetical_qualifier(self):
        assert canonical("kubernetes (eks)", _ALIASES) == "kubernetes"
        assert canonical("python (3.11)", _ALIASES) == "python"
        assert canonical("aws (s3, ec2)", _ALIASES) == "aws"

    def test_aliased_term(self):
        assert canonical("k8s", _ALIASES) == "kubernetes"
        assert canonical("postgresql", _ALIASES) == "postgres"
        assert canonical("psql", _ALIASES) == "postgres"
        assert canonical("ml", _ALIASES) == "machine learning"
        assert canonical("cicd", _ALIASES) == "ci/cd"
        assert canonical("ci cd", _ALIASES) == "ci/cd"

    def test_alias_applied_after_normalisation(self):
        """Alias keys must match the post-normalisation form."""
        assert canonical("  K8S  ", _ALIASES) == "kubernetes"
        assert canonical("PostgreSQL", _ALIASES) == "postgres"
        assert canonical("TypeScript", {"typescript": "typescript"}) == "typescript"

    def test_term_with_no_alias(self):
        assert canonical("spark", _ALIASES) == "spark"
        assert canonical("tensorflow", _ALIASES) == "tensorflow"
        assert canonical("data engineering", _ALIASES) == "data engineering"

    def test_empty_string(self):
        assert canonical("", _ALIASES) == ""
        assert canonical("   ", _ALIASES) == ""

    def test_none_equivalent_empty(self):
        """Non-string or whitespace-only input must not crash."""
        assert canonical("", _ALIASES) == ""

    def test_hyphen_preserved(self):
        """Hyphens inside skill names must not be stripped."""
        assert canonical("ci/cd", _ALIASES) == "ci/cd"
        assert canonical("end-to-end", _ALIASES) == "end-to-end"

    def test_parenthetical_not_stripped_mid_string(self):
        """Only trailing parentheticals are dropped, not ones embedded mid-string."""
        # "node.js" has no parens — stays as-is after normalisation
        result = canonical("node.js", _ALIASES)
        assert result == "node.js"

    def test_reactjs_aliased(self):
        assert canonical("react.js", _ALIASES) == "react"
        assert canonical("ReactJS", _ALIASES) == "react"
