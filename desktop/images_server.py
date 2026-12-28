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

UA = {"User-Agent": "Grove/0.1 (https://github.com/MohammadAlkurd/grove)"}
MAX_BYTES = 8 * 1024 * 1024
TOTAL_BUDGET = 12.0


def _strip_html(text):
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = re.sub(r"\s+", " ", text)
    return html.unescape(text).strip()


def _real_transport(host, ip, parts, deadline):
    """One verified HTTPS GET against a pre-checked address: proper SNI and
    certificate validation, plaintext never leaves the machine."""
    import http.client
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ValueError("The fetch took too long.")
    context = ssl.create_default_context()
    sock = socket.create_connection((ip, 443), timeout=min(8, max(1, remaining)))
    try:
        sock.settimeout(min(8, max(1, deadline - time.monotonic())))
        secure = context.wrap_socket(sock, server_hostname=host)
    except Exception:
        sock.close()
        raise
    connection = http.client.HTTPConnection(host, 443, timeout=min(8, max(1, remaining)))
    connection.sock = secure
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    connection.putrequest("GET", path, skip_host=True)
    connection.putheader("Host", host)
    connection.putheader("User-Agent", UA["User-Agent"])
    connection.putheader("Accept", "image/*,text/html")
    connection.endheaders()
    return connection.getresponse()


_transport = _real_transport  # tests substitute a fake; production never does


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
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https":
        raise ValueError("Only https image addresses are allowed.")
    if parts.port not in (None, 443):
        raise ValueError("Only port 443 is allowed.")
    host = parts.hostname
    if not host:
        raise ValueError("The address has no host.")
    addresses = _checked_addresses(host)
    last_error = None
    response = None
    for ip in addresses[:2]:
        try:
            response = _transport(host, ip, parts, deadline)
            break
        except Exception as error:
            last_error = error
            response = None
            continue
    if response is None:
        raise ValueError("The connection failed: " + str(last_error)[:120])
    if response.status in (301, 302, 303, 307, 308):
        location = response.getheader("Location", "")
        response.close()
        if redirects >= 4:
            raise ValueError("Too many redirects.")
        if not location:
            raise ValueError("The redirect had no target.")
        target = urllib.parse.urljoin(url, location)
        return fetch_url(target, deadline, redirects + 1)
    if response.status != 200:
        response.close()
        raise ValueError("The server answered with status " + str(response.status) + ".")
    ctype = (response.getheader("Content-Type") or "").split(";")[0].strip().lower()
    cap = MAX_BYTES if ctype.startswith("image/") else HTML_CAP if ctype.startswith("text/html") else 0
    if not cap:
        response.close()
        raise ValueError("That address is not an image or a web page.")
    chunks = []
    total = 0
    try:
        while True:
            if time.monotonic() > deadline:
                raise ValueError("The fetch took too long.")
            block = response.read(min(65536, cap + 1 - total))
            if not block:
                break
            chunks.append(block)
            total += len(block)
            if total > cap:
                label = "The image is larger than 8 MB." if ctype.startswith("image/") else "The page is too large."
                raise ValueError(label)
    finally:
        response.close()
    return ctype, dict(response.getheaders()), b"".join(chunks)


HTML_CAP = 512 * 1024


def _extract_page_image(html_text, page_url):
    """The main picture of a web page: og:image, then twitter:image, then
    link rel=image_src. Relative addresses resolve against the page; only
    https candidates are usable. Returns (image_url, page_title)."""
    def attr(tag, name):
        match = re.search(name + r'\s*=\s*"([^"]*)"', tag, re.I)
        if match:
            return html.unescape(match.group(1)).strip()
        match = re.search(name + r"\s*=\s*'([^']*)'", tag, re.I)
        return html.unescape(match.group(1)).strip() if match else ""

    title = ""
    tmatch = re.search(r"<title[^>]*>(.*?)</title>", html_text, re.I | re.S)
    if tmatch:
        title = html.unescape(re.sub(r"\s+", " ", tmatch.group(1))).strip()[:160]
    candidates = []
    for tag in re.findall(r"<meta\s[^>]*>", html_text, re.I):
        prop = (attr(tag, "property") or attr(tag, "name")).lower()
        if prop in ("og:image", "og:image:url", "og:image:secure_url"):
            candidates.append(attr(tag, "content"))
    for tag in re.findall(r"<meta\s[^>]*>", html_text, re.I):
        prop = (attr(tag, "name") or attr(tag, "property")).lower()
        if prop in ("twitter:image", "twitter:image:src"):
            candidates.append(attr(tag, "content"))
    for tag in re.findall(r"<link\s[^>]*>", html_text, re.I):
        if attr(tag, "rel").lower() == "image_src":
            candidates.append(attr(tag, "href"))
    for candidate in candidates:
        if not candidate:
            continue
        resolved = urllib.parse.urljoin(page_url, candidate)
        if urllib.parse.urlsplit(resolved).scheme == "https":
            return resolved, title
    return "", title


def fetch_image_resource(url, deadline):
    """Fetch the picture a URL points at: directly when it is an image, or
    the main picture of the page when it is HTML. Returns a dict with the
    image bytes plus provenance metadata."""
    ctype, _headers, data = fetch_url(str(url), deadline)
    if ctype.startswith("image/"):
        return {"data": data, "ctype": ctype, "image_url": str(url),
                "page_url": str(url), "page_title": ""}
    page = data.decode("utf-8", errors="replace")
    image_url, page_title = _extract_page_image(page, str(url))
    if not image_url:
        raise ValueError("That page does not declare a main picture.")
    ctype2, _headers2, data2 = fetch_url(image_url, deadline)
    if not ctype2.startswith("image/"):
        raise ValueError("The page's main picture is not a usable image.")
    return {"data": data2, "ctype": ctype2, "image_url": image_url,
            "page_url": str(url), "page_title": page_title}


def commons_search(query, count):
    """Commons API generator=search, search order by index, thumburl at 960px,
    only image/* mime. Retries the cirrussearch busy error twice after 2 s."""
    return _commons_query(dict(generator="search", gsrsearch=query, gsrnamespace=6,
                               gsrlimit=min(10, count + 3)), count)


def commons_file(url):
    """Commons credit for a Commons thumbnail or file address, or None."""
    parts = urllib.parse.urlsplit(url)
    path = urllib.parse.unquote(parts.path).split("/")
    if parts.hostname not in {"upload.wikimedia.org", "thumb.wikimedia.org"} or path[1:3] != ["wikipedia", "commons"]:
        return None
    name = path[6] if len(path) > 6 and path[3] == "thumb" else path[-1]
    try:
        return (_commons_query({"titles": "File:" + name}, 1) or [None])[0]
    except ValueError:
        return None


def _commons_query(params, count):
    params = dict(params, action="query", prop="imageinfo", iiprop="url|mime|size|extmetadata",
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
    from mcp.server.fastmcp import FastMCP
    from mcp.types import ImageContent

    server = FastMCP("images")

    @server.tool(name="find_images", description=(
        "Search Wikimedia Commons for pictures, diagrams and photos. Returns titles, descriptions, "
        "credits and addresses only; nothing is downloaded. Use a short subject such as "
        "'full adder circuit', not a full question."))
    def find_images(query: str, count: int = 5):
        if not query or not query.strip() or len(query) > 120:
            raise ValueError("The search subject must be 1 to 120 characters.")
        found = commons_search(query.strip(), max(1, min(8, int(count or 5))))
        if not found:
            return "No pictures found for that subject."
        return json.dumps([{"title": f["title"], "description": f["description"], "credit": f["credit"],
                            "url": f["thumburl"]} for f in found], ensure_ascii=False)

    @server.tool(name="fetch_image", description=(
        "Fetch one picture from an https address that appeared in a search result or "
        "that the learner gave you. The address may be an image file or a web page — "
        "for a page its main picture is used. Say why you picked this address."))
    def fetch_image(url: str, why: str = ""):
        deadline = time.monotonic() + TOTAL_BUDGET
        try:
            found = fetch_image_resource(str(url), deadline)
        except ValueError:
            raise
        except Exception as error:
            raise ValueError("The picture could not be fetched: " + str(error)[:100])
        mime = _mime(found["ctype"])
        if not mime:
            raise ValueError("That address is not a usable image type.")
        host = urllib.parse.urlsplit(found["page_url"]).hostname or ""
        meta = {"title": found["page_title"] or host, "description": "", "source": found["page_url"],
                "credit": {"author": host, "license": ""}, "imageUrl": found["image_url"]}
        commons = commons_file(found["image_url"])
        if commons:
            meta.update({k: commons[k] for k in ("title", "description", "source", "credit")})
        return [ImageContent(type="image", data=base64.b64encode(found["data"]).decode(),
                             mimeType=mime, _meta=meta)]

    server.run()


if __name__ == "__main__":
    main()
