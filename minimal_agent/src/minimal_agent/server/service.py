"""Small helpers the routes share."""


def display_name(name: str) -> str:
    return name.replace("_", " ").replace("-", " ").title()
