"""Grove's built-in image server — one FastMCP stdio server run by the
.venv-mcp interpreter. Finds pictures on Wikimedia Commons and fetches them.
Only stdlib networking; every fetch is HTTPS, port 443, DNS-checked against
non-global addresses, redirects re-checked, 8 MB cap, 12 s total."""
import html
import ipaddress
import json
import re
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

UA = {"User-Agent": "Grove/0.1 (desktop study app)"}
MAX_BYTES = 8 * 1024 * 1024
TOTAL_BUDGET = 12.0


def _strip_html(text):
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = re.sub(r"\s+", " ", text)
    return html.unescape(text).strip()


def _checked_addresses(host):
    """Resolve and refuse anything but global unicast addresses."""
    try:
        infos = socket.getaddrinfo(host, 443, socket.AF_UNSPEC, socket.SOCK_STREAM)
    except socket.gaierror:
        raise ValueError("The host could not be resolved.")
    addresses = []
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise ValueError("That address is not a public internet address.")
        addresses.append(info[4][0])
    if not addresses:
        raise ValueError("The host could not be resolved.")
    return addresses


def fetch_url(url, deadline, redirects=0):
    """HTTPS-only verified fetch: resolve the host, refuse non-global
    addresses, CONNECT to the checked address with proper SNI and certificate
    validation, re-check every redirect. Returns (content_type, headers, body)."""
    import http.client
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https":
        raise ValueError("Only https image addresses are allowed.")
    if parts.port not in (None, 443):
        raise ValueError("Only port 443 is allowed.")
    host = parts.hostname
    if not host:
        raise ValueError("The address has no host.")
    addresses = _checked_addresses(host)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ValueError("The fetch took too long.")
    context = ssl.create_default_context()
    last_error = None
    response = None
    for ip in addresses[:2]:
        try:
            sock = socket.create_connection((ip, 443), timeout=min(8, max(1, remaining)))
            sock.settimeout(min(8, max(1, deadline - time.monotonic())))
            secure = context.wrap_socket(sock, server_hostname=host)
            connection = http.client.HTTPConnection(host, 443, timeout=min(8, max(1, remaining)))
            connection.sock = secure
            path = parts.path or "/"
            if parts.query:
                path += "?" + parts.query
            connection.putrequest("GET", path)
            connection.putheader("Host", host)
            connection.putheader("User-Agent", UA["User-Agent"])
            connection.putheader("Accept", "image/*")
            connection.endheaders()
            response = connection.getresponse()
            break
        except (OSError, ssl.SSLError, http.client.HTTPException) as error:
            last_error = error
            response = None
            try:
                sock.close()
            except (OSError, UnboundLocalError):
                pass
            continue
    if response is None:
        raise ValueError("The connection failed: " + str(last_error)[:120])
    if response.status in (301, 302, 303, 307, 308):
        location = response.getheader("Location", "")
        response.close()
        if redirects >= 3:
            raise ValueError("Too many redirects.")
        if not location:
            raise ValueError("The redirect had no target.")
        target = urllib.parse.urljoin(url, location)
        return fetch_url(target, deadline, redirects + 1)
    if response.status != 200:
        response.close()
        raise ValueError("The server answered with status " + str(response.status) + ".")
    ctype = (response.getheader("Content-Type") or "").split(";")[0].strip().lower()
    if not ctype.startswith("image/"):
        response.close()
        raise ValueError("That address is not an image.")
    chunks = []
    total = 0
    try:
        while True:
            if time.monotonic() > deadline:
                raise ValueError("The fetch took too long.")
            block = response.read(min(65536, MAX_BYTES + 1 - total))
            if not block:
                break
            chunks.append(block)
            total += len(block)
            if total > MAX_BYTES:
                raise ValueError("The image is larger than 8 MB.")
    finally:
        response.close()
    return ctype, {}, b"".join(chunks)


def commons_search(query, count):
    """Commons API generator=search, search order by index, thumburl at 960px,
    only image/* mime. Retries the cirrussearch busy error twice after 2 s."""
    params = dict(action="query", generator="search", gsrsearch=query, gsrnamespace=6,
                  gsrlimit=min(10, count + 3), prop="imageinfo", iiprop="url|mime|size|extmetadata",
                  iiurlwidth=960, format="json")
    url = "https://commons.wikimedia.org/w/api.php?" + urllib.parse.urlencode(params)
    data = None
    for attempt in range(3):
        request = urllib.request.Request(url, headers=UA)
        try:
            with urllib.request.urlopen(request, timeout=12) as response:
                data = json.loads(response.read())
        except (urllib.error.URLError, ValueError, OSError) as error:
            raise ValueError("Wikimedia Commons could not be reached: " + str(error)[:120])
        error = data.get("error") or {}
        if error.get("code") == "cirrussearch-too-busy-error":
            if attempt < 2:
                time.sleep(2)
                continue
            raise ValueError("Wikimedia Commons is busy. Try again shortly.")
        if error:
            raise ValueError("Wikimedia Commons answered: " + str(error.get("info", "error"))[:120])
        break
    pages = (data.get("query") or {}).get("pages") or {}
    ordered = sorted(pages.values(), key=lambda page: page.get("index", 999))
    out = []
    for page in ordered:
        info = (page.get("imageinfo") or [{}])[0]
        mime = info.get("mime", "")
        if not mime.startswith("image/"):
            continue
        thumb = info.get("thumburl")
        if not thumb:
            continue
        meta = info.get("extmetadata") or {}

        def value(key):
            return (meta.get(key) or {}).get("value", "")

        out.append({
            "title": page.get("title", "").replace("File:", "", 1).rsplit(".", 1)[0][:160],
            "description": _strip_html(value("ImageDescription"))[:300],
            "source": info.get("descriptionurl", ""),
            "credit": {"author": _strip_html(value("Artist"))[:160],
                       "license": _strip_html(value("LicenseShortName"))[:80]},
            "thumburl": thumb,
        })
        if len(out) >= count:
            break
    return out


def _mime(ctype):
    if "png" in ctype:
        return "image/png"
    if "jpeg" in ctype or "jpg" in ctype:
        return "image/jpeg"
    if "webp" in ctype:
        return "image/webp"
    if "gif" in ctype:
        return "image/gif"
    return ""


def main():
    import base64
    from mcp.server.fastmcp import FastMCP, Image
    from mcp.types import ImageContent

    server = FastMCP("images")

    @server.tool(name="find_images", description=(
        "Find pictures, diagrams and photos on Wikimedia Commons and fetch them. "
        "Use a short subject such as 'full adder circuit', not a full question."))
    def find_images(query: str, count: int = 3):
        if not query or not query.strip() or len(query) > 120:
            raise ValueError("The search subject must be 1 to 120 characters.")
        count = max(1, min(4, int(count or 3)))
        found = commons_search(query.strip(), count)
        if not found:
            return "No pictures found for that subject."
        blocks = []
        deadline = time.monotonic() + TOTAL_BUDGET
        for item in found:
            try:
                ctype, _headers, data = fetch_url(item["thumburl"], deadline)
            except ValueError:
                continue
            mime = _mime(ctype)
            if not mime:
                continue
            blocks.append(ImageContent(
                type="image", data=base64.b64encode(data).decode(), mimeType=mime,
                _meta={key: item[key] for key in ("title", "description", "source", "credit")}))
        if not blocks:
            raise ValueError("The pictures could not be downloaded.")
        return blocks

    @server.tool(name="fetch_image", description=(
        "Fetch one picture from an https image address that appeared in a search result "
        "or that the learner gave you."))
    def fetch_image(url: str):
        deadline = time.monotonic() + TOTAL_BUDGET
        ctype, _headers, data = fetch_url(str(url), deadline)
        mime = _mime(ctype)
        if not mime:
            raise ValueError("That address is not a usable image type.")
        return [ImageContent(type="image", data=base64.b64encode(data).decode(), mimeType=mime)]

    server.run()


if __name__ == "__main__":
    main()
