import re

REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def parse_request_id(value, required=False):
    text = (value or "").strip()
    if not text:
        if required:
            raise ValueError("Request id is missing.")
        return None
    if not REQUEST_ID_RE.fullmatch(text):
        raise ValueError("Request id is not valid.")
    return text
