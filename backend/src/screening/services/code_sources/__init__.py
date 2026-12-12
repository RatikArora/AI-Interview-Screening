"""Where the candidate's own code comes from. GitHub today; the interface is
one function returning snippets, so a second source adds a module here."""

from screening.services.code_sources.github import fetch_recent_code

__all__ = ["fetch_recent_code"]
