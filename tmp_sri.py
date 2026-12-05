import hashlib
import base64
import urllib.request

urls = [
    "https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.3/font/bootstrap-icons.min.css",
    "https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css",
    "https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/js/bootstrap.bundle.min.js",
]
for url in urls:
    data = urllib.request.urlopen(url, timeout=30).read()
    digest = base64.b64encode(hashlib.sha384(data).digest()).decode()
    print(url.split("/")[-1], "sha384-" + digest, "bytes", len(data))
