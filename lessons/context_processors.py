SECTIONS = {
    "home": "today",
    "review": "review",
    "review-settings": "review",
    "lesson-list": "library",
    "lesson-detail": "library",
    "lesson-create": "library",
    "lesson-edit": "library",
    "lesson-import": "library",
    "lesson-import-status": "library",
    "source-create": "library",
    "word-list": "words",
    "word-detail": "words",
    "practice": "practice",
    "journal-list": "journal",
    "journal-create": "journal",
    "journal-detail": "journal",
    "journal-edit": "journal",
    "progress": "progress",
    "chat": "chat",
}


def navigation(request):
    """Which sidebar entry is the current page, and how many reviews are waiting."""
    from .srs import queue  # imported here so settings load before models

    match = getattr(request, "resolver_match", None)
    name = match.url_name if match else ""
    if name not in SECTIONS:  # admin, JSON endpoints and errors skip the count
        return {"nav_section": ""}
    return {"nav_section": SECTIONS[name], "review_due": lambda: len(queue()["cards"])}
