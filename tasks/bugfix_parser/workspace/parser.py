"""Simple key=value config parser. NOTE: contains intentional bug(s)."""


def parse_config(text):
    result = {}
    for line in text.splitlines():
        stripped = line.strip()
        # BUG: comment / blank lines are not skipped
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        # BUG: int conversion is never applied
        result[key] = value
    return result
