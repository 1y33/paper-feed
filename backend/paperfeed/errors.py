"""Domain errors translated to HTTP statuses once, at the API boundary."""


class PaperFeedError(Exception):
    """Base class for expected, user-facing failures."""


class InvalidArxivId(PaperFeedError):
    """The paper id does not look like an arXiv identifier."""


class UpstreamError(PaperFeedError):
    """An upstream service (arXiv, Semantic Scholar) failed in a way worth reporting."""
