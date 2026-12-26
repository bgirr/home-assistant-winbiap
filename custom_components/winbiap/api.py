"""Async client and HTML parser for WinBIAP WebOPAC."""

from __future__ import annotations

import asyncio
import logging
import re
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from hashlib import sha256
from html.parser import HTMLParser
from typing import ClassVar
from urllib.parse import unquote, urljoin, urlparse

from aiohttp import (
    ClientConnectionError,
    ClientConnectorCertificateError,
    ClientConnectorDNSError,
    ClientError,
    ClientResponse,
    ClientSession,
)

from .models import WinBiapAccount, WinBiapLoan

_LOGGER = logging.getLogger(__name__)

LOGIN_PATH = "user/login.aspx"
LOGIN_NAME = "ctl00$ContentPlaceHolderMain$TextBoxLoginName"
LOGIN_PASSWORD = "ctl00$ContentPlaceHolderMain$TextBoxLoginPassword"
LOGIN_BUTTON = "ctl00$ContentPlaceHolderMain$ButtonLogin"

_DATE_RE = re.compile(r"\b(\d{1,2})[.\-/](\d{1,2})[.\-/](\d{4})\b")
_SPACE_RE = re.compile(r"\s+")
_LOAN_LINK_RE = re.compile(
    r"(?:loan|borrow|lending|media|ausleih|entleih)", re.IGNORECASE
)
_RENEWABLE_RE = re.compile(r"(?:verlänger|renew)", re.IGNORECASE)
_NOT_RENEWABLE_RE = re.compile(
    r"(?:nicht\s+verlänger|keine\s+verlänger|not\s+renew)", re.IGNORECASE
)


class WinBiapError(Exception):
    """Base exception for WinBIAP communication errors."""


class WinBiapCannotConnect(WinBiapError):
    """Raised when the WebOPAC cannot be reached or parsed."""

    def __init__(
        self,
        message="request_failed",
        *,
        category="connection",
        retry_after=0,
        http_status=None,
    ):
        super().__init__(message)
        self.category = category
        self.retry_after = retry_after
        self.http_status = http_status


def http_failure(status: int, retry_after: str = "") -> WinBiapCannotConnect:
    """Safe HTTP diagnostics shared by both transports, without response bodies."""
    delay = 0
    try:
        delay = max(0, int(retry_after))
    except ValueError:
        with suppress(ValueError, TypeError, OverflowError):
            delay = max(
                0,
                (
                    parsedate_to_datetime(retry_after) - datetime.now(UTC)
                ).total_seconds(),
            )
    return WinBiapCannotConnect(
        f"http_{status}",
        category="rate_limited"
        if status == 429
        else "server"
        if status >= 500
        else "http",
        retry_after=delay,
        http_status=status,
    )


class WinBiapInvalidAuth(WinBiapError):
    """Raised when the server rejects the supplied credentials."""


class WinBiapUnsupportedPage(WinBiapError):
    """Raised when no supported account layout can be found."""


@dataclass(slots=True)
class _Node:
    tag: str
    attrs: dict[str, str]
    children: list[_Node] = field(default_factory=list)
    text_parts: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        """Return normalized descendant text."""
        parts = [*self.text_parts]
        parts.extend(child.text for child in self.children)
        return _normalize(" ".join(parts))

    def descendants(self, tag: str | None = None) -> list[_Node]:
        """Return all descendant nodes, optionally filtered by tag."""
        result: list[_Node] = []
        for child in self.children:
            if tag is None or child.tag == tag:
                result.append(child)
            result.extend(child.descendants(tag))
        return result


class _TreeParser(HTMLParser):
    """Small, dependency-free HTML tree builder for server-rendered pages."""

    _VOID_TAGS: ClassVar[set[str]] = {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "source",
        "track",
        "wbr",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("document", {})
        self._stack = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = _Node(tag.lower(), {key.lower(): value or "" for key, value in attrs})
        self._stack[-1].children.append(node)
        if tag.lower() not in self._VOID_TAGS:
            self._stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag.lower() not in self._VOID_TAGS:
            self._stack.pop()

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        for index in range(len(self._stack) - 1, 0, -1):
            if self._stack[index].tag == tag:
                del self._stack[index:]
                return

    def handle_data(self, data: str) -> None:
        if data.strip():
            self._stack[-1].text_parts.append(data)


def _tree(html: str) -> _Node:
    parser = _TreeParser()
    parser.feed(html)
    return parser.root


def _normalize(value: str) -> str:
    return _SPACE_RE.sub(" ", value).strip()


def normalize_base_url(base_url: str) -> str:
    """Normalize and validate a WebOPAC base URL."""
    value = base_url.strip()
    if "://" not in value:
        value = f"https://{value}"
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("WebOPAC URL has no hostname")
    # Provider catalog links are often still published as HTTP. Credentials
    # must never be submitted over an unencrypted connection.
    parsed = parsed._replace(scheme="https")

    path = parsed.path.rstrip("/")
    for suffix in ("/index.aspx", "/user/login.aspx"):
        if path.lower().endswith(suffix):
            path = path[: -len(suffix)]
            break
    return parsed._replace(path=f"{path}/", params="", query="", fragment="").geturl()


def account_unique_id(base_url: str, library_card: str) -> str:
    """Create a privacy-preserving stable account identifier."""
    material = f"{normalize_base_url(base_url).lower()}\0{library_card.strip().lower()}"
    return sha256(material.encode()).hexdigest()


def library_title(base_url: str) -> str:
    """Return a non-sensitive title derived from the WebOPAC URL."""
    parsed = urlparse(normalize_base_url(base_url))
    return parsed.path.strip("/").split("/")[-1] or parsed.hostname or "WinBIAP"


def parse_hidden_fields(html: str) -> dict[str, str]:
    """Extract ASP.NET hidden fields from a page."""
    result: dict[str, str] = {}
    for node in _tree(html).descendants("input"):
        if node.attrs.get("type", "").lower() != "hidden":
            continue
        if name := node.attrs.get("name"):
            result[name] = node.attrs.get("value", "")
    return result


MAX_POW_ATTEMPTS = 2_000_000
# Deliberately accept only the observed BunkerWeb solver, never execute JS.
_POW_SCRIPT = re.compile(
    r"async function digestMessage\(a\)\{return hex\(a\)\}"
    r"\(async\(\)=>\{for\(var a=0;!\(await digestMessage\("
    r'"([A-Za-z0-9]{1,128})"\+a\.toString\(\)\)\)'
    r'\.startsWith\("0000"\);\)a\+\+;'
    r'document\.getElementById\("challenge"\)\.value=a\.toString\(\),'
    r'document\.getElementById\("form"\)\.submit\(\)\}\)\(\)\s*$'
)


def has_login_form(html: str) -> bool:
    """Require one ASP.NET form containing the actual credential inputs."""
    return any(
        {LOGIN_NAME, LOGIN_PASSWORD, "__VIEWSTATE"}.issubset(
            {node.attrs.get("name") for node in form.descendants("input")}
        )
        for form in _tree(html).descendants("form")
    )


def _relative_path(value: str) -> bool:
    """Reject ambiguous, absolute, encoded or non-path redirect targets."""
    parsed = urlparse(value)
    return bool(
        value.startswith("/")
        and not value.startswith("//")
        and not parsed.scheme
        and not parsed.netloc
        and not parsed.fragment
        and "\\" not in value
        and unquote(value) == value
        and all(ord(char) > 32 and ord(char) != 127 for char in value)
        and not any(part in {".", ".."} for part in parsed.path.split("/"))
    )


def parse_challenge(html: str) -> tuple[str, str] | None:
    """Recognize only the supported form and SHA-256 four-zero solver."""
    root = _tree(html)
    forms = root.descendants("form")
    candidates = [
        form
        for form in forms
        if form.attrs.get("action") == "/challenge"
        or any(n.attrs.get("name") == "challenge" for n in form.descendants("input"))
    ]
    if not candidates:
        return None
    if len(candidates) != 1:
        raise WinBiapUnsupportedPage("unsupported_challenge")
    form = candidates[0]
    inputs = form.descendants("input")
    fields = {n.attrs.get("name"): n for n in inputs}
    scripts = "\n".join("".join(n.text_parts) for n in root.descendants("script"))
    match = _POW_SCRIPT.search(scripts)
    if (
        form.attrs.get("action") != "/challenge"
        or form.attrs.get("method", "").lower() != "post"
        or form.attrs.get("id") != "form"
        or len(inputs) != 2
        or set(fields) != {"challenge", "next"}
        or any(n.attrs.get("type", "").lower() != "hidden" for n in inputs)
        or fields["challenge"].attrs.get("id") != "challenge"
        or not match
        or "sha256_K=[1116352408,1899447441" not in scripts
        or "function hex(a){return rstr2hex(rstr(a,sha256_K))}" not in scripts
    ):
        raise WinBiapUnsupportedPage("unsupported_challenge")
    next_path = fields["next"].attrs.get("value", "")
    if not _relative_path(next_path):
        raise WinBiapUnsupportedPage("unsafe_challenge_next")
    return match[1], next_path


def solve_challenge(seed: str, max_attempts: int = MAX_POW_ATTEMPTS) -> str:
    """Bound CPU work; called outside the event loop."""
    if not re.fullmatch(r"[A-Za-z0-9]{1,128}", seed):
        raise WinBiapUnsupportedPage("unsupported_challenge_seed")
    if not 0 <= max_attempts <= MAX_POW_ATTEMPTS:
        raise WinBiapUnsupportedPage("invalid_challenge_work_limit")
    for nonce in range(max_attempts):
        if sha256(f"{seed}{nonce}".encode()).digest()[:2] == b"\x00\x00":
            return str(nonce)
    raise WinBiapUnsupportedPage("challenge_work_limit")


def _parse_date(value: str):
    if match := _DATE_RE.search(value):
        return datetime.strptime(".".join(match.groups()), "%d.%m.%Y").date()
    return None


def _header_key(value: str) -> str | None:
    normalized = value.casefold().replace("-", " ").replace("_", " ")
    aliases = {
        "title": ("titel", "title", "medium"),
        "author": ("autor", "verfasser", "author"),
        "due_date": ("fällig", "frist", "rückgabe", "due"),
        "media_type": ("medienart", "medientyp", "media type"),
        "barcode": ("exemplarnummer", "barcode", "strichcode"),
        "branch": ("zweigstelle", "filiale", "branch"),
        "renewable": ("verlänger", "renew"),
    }
    for key, words in aliases.items():
        if any(word in normalized for word in words):
            return key
    return None


def _node_identifier(node: _Node, title: str, due_date: date) -> str:
    for attribute in ("data-id", "data-item-id", "data-barcode", "id"):
        if (value := node.attrs.get(attribute)) and not value.startswith("ctl00_"):
            return value
    for child in node.descendants():
        for attribute in ("data-id", "data-item-id", "value"):
            if (
                (value := child.attrs.get(attribute))
                and len(value) >= 3
                and value.lower() not in {"true", "false", "on"}
            ):
                return value
        if href := child.attrs.get("href"):
            match = re.search(
                r"(?:id|item|media|exemplar)=([^&#]+)", href, re.IGNORECASE
            )
            if match:
                return match.group(1)
    return sha256(f"{title}\0{due_date.isoformat()}".encode()).hexdigest()[:20]


def _cover_url(node: _Node, base_url: str) -> str | None:
    for image in node.descendants("img"):
        # WebOPAC loads real covers lazily; src initially holds a media icon.
        for attribute in ("data-src", "data-original", "src"):
            source = image.attrs.get(attribute, "").strip()
            if not source or any(
                word in source.casefold() for word in ("logo", "icon", "spacer")
            ):
                continue
            try:
                candidate = urljoin(base_url, source)
                parsed = urlparse(candidate)
            except ValueError:
                continue
            if (
                parsed.scheme == "https"
                and parsed.hostname
                and parsed.username is None
                and parsed.password is None
            ):
                return candidate
    return None


def _loan_from_mapping(
    mapping: dict[str, str], node: _Node, base_url: str
) -> WinBiapLoan | None:
    # Dates in renewal notices, membership details and unrelated columns
    # are not loan deadlines. Require both fields on the same record.
    due_date = _parse_date(mapping.get("due_date", ""))
    if due_date is None:
        return None
    title = _normalize(mapping.get("title", ""))
    if not title:
        return None

    renewable_text = mapping.get("renewable", "") or node.text
    renewable: bool | None = None
    if _NOT_RENEWABLE_RE.search(renewable_text):
        renewable = False
    elif _RENEWABLE_RE.search(renewable_text):
        renewable = True

    return WinBiapLoan(
        item_id=_node_identifier(node, title, due_date),
        title=title,
        due_date=due_date,
        author=_normalize(mapping.get("author", "")) or None,
        media_type=_normalize(mapping.get("media_type", "")) or None,
        barcode=_normalize(mapping.get("barcode", "")) or None,
        branch=_normalize(mapping.get("branch", "")) or None,
        cover_url=_cover_url(node, base_url),
        renewable=renewable,
    )


def parse_loans(html: str, base_url: str) -> tuple[WinBiapLoan, ...]:
    """Parse loan rows or cards from a WinBIAP account page."""
    root = _tree(html)
    loans: list[WinBiapLoan] = []
    renewal_groups: dict[int, bool | None] = {}
    group = None
    for node in root.descendants():
        if node.tag in {"h1", "h2", "h3", "h4"}:
            group = None
            if "medien" in node.text.casefold() and _RENEWABLE_RE.search(node.text):
                group = not bool(_NOT_RENEWABLE_RE.search(node.text))
        renewal_groups[id(node)] = group
    parents = {
        id(child): parent
        for parent in [root, *root.descendants()]
        for child in parent.children
    }

    def with_cover(loan: WinBiapLoan, node: _Node) -> WinBiapLoan:
        # Desktop WebOPAC nests a metadata table beside the lazy-loaded cover.
        # Stay inside the nearest single-media wrapper; never borrow a sibling's image.
        if loan.renewable is None and renewal_groups.get(id(node)) is not None:
            loan = replace(loan, renewable=renewal_groups[id(node)])
        if loan.cover_url:
            return loan
        parent = parents.get(id(node))
        if parent and "toggleDetails" in node.attrs.get("class", "").split():
            siblings = parent.children
            index = next(i for i, child in enumerate(siblings) if child is node)
            if index + 1 < len(siblings):
                detail = siblings[index + 1]
                if (
                    detail.tag == "tr"
                    and "rowDetails" in detail.attrs.get("class", "").split()
                ):
                    return replace(loan, cover_url=_cover_url(detail, base_url))
        current = node
        while parent := parents.get(id(current)):
            current = parent
            if "media-wrapper" in current.attrs.get("class", "").split():
                return replace(
                    loan, cover_url=loan.cover_url or _cover_url(current, base_url)
                )
        return loan

    def inside_details(node: _Node) -> bool:
        while node is not None:
            if "rowdetails" in node.attrs.get("class", "").lower().split():
                return True
            node = parents.get(id(node))
        return False

    for table in root.descendants("table"):
        if inside_details(table):
            continue
        rows = [
            row
            for section in table.children
            for row in (
                section.children if section.tag in {"thead", "tbody"} else [section]
            )
            if row.tag == "tr" and not inside_details(row)
        ]
        header_map: dict[int, str] = {}
        for row in rows:
            headers = [child for child in row.children if child.tag == "th"]
            if headers:
                header_map = {
                    index: key
                    for index, header in enumerate(headers)
                    if (key := _header_key(header.text)) is not None
                }
                continue
            cells = [child for child in row.children if child.tag == "td"]
            if not cells:
                continue
            mapping = {
                key: cells[index].text
                for index, key in header_map.items()
                if index < len(cells)
            }
            if loan := _loan_from_mapping(mapping, row, base_url):
                loans.append(with_cover(loan, row))

    if not loans:
        for node in root.descendants():
            classes = node.attrs.get("class", "").casefold()
            if (
                inside_details(node)
                or not classes
                or not any(
                    word in classes for word in ("loan", "borrow", "medium", "ausleih")
                )
            ):
                continue
            mapping: dict[str, str] = {}
            for child in node.descendants():
                if inside_details(child):
                    continue
                child_classes = child.attrs.get("class", "")
                if key := _header_key(child_classes):
                    mapping[key] = child.text
            if loan := _loan_from_mapping(mapping, node, base_url):
                loans.append(with_cover(loan, node))

    unique = {loan.item_id: loan for loan in loans}
    return tuple(sorted(unique.values(), key=lambda loan: (loan.due_date, loan.title)))


def find_account_url(html: str, response_url: str) -> str | None:
    """Find the most likely loan/account link after login."""
    candidates: list[tuple[int, str]] = []
    for link in _tree(html).descendants("a"):
        href = link.attrs.get("href", "")
        text = link.text
        if (
            not href
            or href.casefold().startswith("javascript:")
            or "logout" in href.casefold()
        ):
            continue
        score = 0
        if _LOAN_LINK_RE.search(href):
            score += 3
        if _LOAN_LINK_RE.search(text):
            score += 4
        if "/user/" in urljoin(response_url, href).casefold():
            score += 1
        if score:
            candidates.append((score, urljoin(response_url, href)))
    return max(candidates, default=(0, ""))[1] or None


def page_is_login(html: str, response_url: str) -> bool:
    """Return whether a response is the login page."""
    return LOGIN_NAME in html or response_url.casefold().endswith("/user/login.aspx")


def credentials_rejected(html: str) -> bool:
    """Require an explicit credential error, not just a login redirect."""
    text = _tree(html).text.casefold()
    return bool(
        re.search(
            r"(?:passwort|kennwort|zugangsdaten|ausweisnummer|benutzernummer)"
            r".{0,60}(?:falsch|ungültig|nicht korrekt|nicht richtig)|"
            r"(?:falsches|ungültiges)\s+(?:passwort|kennwort)|"
            r"(?:invalid|incorrect|wrong)\s+(?:password|credentials)",
            text,
        )
    )


class WinBiapClient:
    """Read-only client; the caller owns and cleans up the supplied session."""

    def __init__(
        self,
        session: ClientSession,
        base_url: str,
        library_card: str,
        password: str,
    ) -> None:
        self._session = session
        self.base_url = normalize_base_url(base_url)
        self._library_card = library_card.strip()
        self._password = password
        self._account_url: str | None = None

    async def _text(self, response: ClientResponse) -> str:
        response.raise_for_status()
        return await response.text(errors="replace")

    def _safe_url(self, url: str) -> str:
        expected = urlparse(self.base_url)
        actual = urlparse(url)
        if (
            (actual.scheme, actual.hostname, actual.port)
            != (expected.scheme, expected.hostname, expected.port)
            or actual.username is not None
            or actual.password is not None
        ):
            raise WinBiapUnsupportedPage("cross_origin_response")
        return url

    async def _request(self, method: str, url: str, *, data=None) -> tuple[str, str]:
        for attempt in range(3):
            try:
                async with asyncio.timeout(15):
                    return await self._request_once(method, url, data=data)
            except (ClientError, TimeoutError, WinBiapCannotConnect) as err:
                if isinstance(err, WinBiapCannotConnect):
                    failure = err
                else:
                    category = (
                        "tls"
                        if isinstance(err, ClientConnectorCertificateError)
                        else "dns"
                        if isinstance(err, ClientConnectorDNSError)
                        else "timeout"
                        if isinstance(err, TimeoutError)
                        else "connection"
                    )
                    failure = WinBiapCannotConnect(category=category)
                if (
                    (
                        isinstance(err, ClientError)
                        and not isinstance(err, ClientConnectionError)
                    )
                    or method != "GET"
                    or attempt == 2
                    or failure.category == "tls"
                    or (
                        failure.http_status is not None
                        and failure.http_status < 500
                        and failure.http_status != 429
                    )
                    or failure.retry_after > 3
                ):
                    raise failure from None
                await asyncio.sleep(max((1, 3)[attempt], failure.retry_after))
        raise AssertionError("unreachable")

    async def _request_once(
        self, method: str, url: str, *, data=None
    ) -> tuple[str, str]:
        """Keep credentials, challenge answers and cookies on the library origin."""
        for _ in range(6):
            self._safe_url(url)
            async with self._session.request(
                method, url, data=data, allow_redirects=False
            ) as response:
                _LOGGER.debug("WinBIAP response: HTTP %d", response.status)
                if response.status in {301, 302, 303, 307, 308}:
                    location = response.headers.get("Location")
                    if not location:
                        raise WinBiapUnsupportedPage("missing_redirect_target")
                    url = self._safe_url(urljoin(url, location))
                    if response.status == 303 or (
                        response.status in {301, 302} and method == "POST"
                    ):
                        method, data = "GET", None
                    continue
                if response.status >= 400:
                    raise http_failure(
                        response.status, response.headers.get("Retry-After", "")
                    )
                return await self._text(response), str(response.url)
        raise WinBiapUnsupportedPage("redirect_limit")

    async def async_login(self) -> tuple[str, str]:
        """Authenticate and return the landing page HTML and URL."""
        login_url = urljoin(self.base_url, LOGIN_PATH)
        stage = "login_page"
        try:
            _LOGGER.debug("WinBIAP request started: login_page")
            login_html, _ = await self._request("GET", login_url)
            if any(
                frame.attrs.get("id") == "capjs-frame"
                for frame in _tree(login_html).descendants("iframe")
            ):
                raise WinBiapUnsupportedPage("browser_verification_required")
            if challenge := parse_challenge(login_html):
                stage = "challenge"
                _LOGGER.debug("WinBIAP bot challenge detected")
                seed, next_path = challenge
                nonce = await asyncio.to_thread(solve_challenge, seed)
                login_html, _ = await self._request(
                    "POST",
                    urljoin(self.base_url, "/challenge"),
                    data={"challenge": nonce, "next": next_path},
                )
                if not has_login_form(login_html):
                    raise WinBiapUnsupportedPage("challenge_not_completed")
                _LOGGER.debug("WinBIAP bot challenge completed")
            if not has_login_form(login_html):
                _LOGGER.warning(
                    "WinBIAP login page is unsupported: missing form fields"
                )
                raise WinBiapUnsupportedPage("Expected WebOPAC login form not found")
            payload = parse_hidden_fields(login_html)
            payload.update(
                {
                    LOGIN_NAME: self._library_card,
                    LOGIN_PASSWORD: self._password,
                    LOGIN_BUTTON: "Anmelden",
                }
            )
            stage = "login_submit"
            _LOGGER.debug("WinBIAP request started: login_submit")
            html, response_url = await self._request("POST", login_url, data=payload)
        except (ClientError, TimeoutError, UnicodeError) as err:
            _LOGGER.warning(
                "WinBIAP request failed at %s: %s", stage, type(err).__name__
            )
            raise WinBiapCannotConnect("request_failed") from None

        if page_is_login(html, response_url):
            _LOGGER.warning("WinBIAP login returned the login page")
            if credentials_rejected(html):
                raise WinBiapInvalidAuth("credentials_rejected")
            raise WinBiapCannotConnect(
                "login_not_completed", category="session_expired"
            )
        account_link = find_account_url(html, response_url)
        self._account_url = account_link or response_url
        _LOGGER.debug(
            "WinBIAP login submit completed; account link found: %s",
            bool(account_link),
        )
        return html, response_url

    async def _async_get_wishlist(self, url: str):
        """Fetch the signed-in own list with bounded, read-only pagination."""
        from .account_features import parse_wishlist, wishlist_next_page

        records = {}
        page_number, method, payload = 1, "GET", None
        for _ in range(20):
            page, response_url = await self._request(method, url, data=payload)
            if page_is_login(page, response_url):
                raise WinBiapUnsupportedPage("wishlist_session_expired")
            items = parse_wishlist(page, response_url)
            if any(item.item_id in records for item in items):
                raise WinBiapUnsupportedPage("wishlist_duplicate_page")
            records.update((item.item_id, item) for item in items)
            action = wishlist_next_page(page, response_url, page_number)
            if action is None:
                return tuple(records.values())
            if not items:
                raise WinBiapUnsupportedPage("wishlist_empty_pagination")
            page_number, method, url, payload = action
            if method == "POST":
                payload = {**parse_hidden_fields(page), **payload}
        raise WinBiapUnsupportedPage("wishlist_page_limit")

    async def async_get_account(self) -> WinBiapAccount:
        """Retry a session lost after login once; never stop polling for it."""
        for attempt in range(2):
            try:
                return await self._async_get_account_once()
            except WinBiapCannotConnect as err:
                if str(err) != "account_session_expired" or attempt:
                    raise
                self._account_url = None
        raise AssertionError("unreachable")

    async def async_reset_session(self):
        """Discard this account's rejected session before a bounded fresh login."""
        self._account_url = None
        self._session.cookie_jar.clear()

    async def _async_get_account_once(self) -> WinBiapAccount:
        """Fetch and parse the current account state."""
        landing_html = None
        if self._account_url is not None:
            try:
                landing_html, landing_url = await self._request(
                    "GET", self._account_url
                )
            except WinBiapCannotConnect as err:
                if err.http_status not in {400, 401, 403}:
                    raise
                _LOGGER.info(
                    "WinBIAP stored session rejected (HTTP %s); trying a fresh login",
                    err.http_status,
                )
                await self.async_reset_session()
                landing_html = None
            if landing_html is not None and page_is_login(landing_html, landing_url):
                self._account_url = None
                landing_html = None
            elif landing_html is not None and any(
                n.attrs.get("id") == "capjs-frame"
                for n in _tree(landing_html).descendants("iframe")
            ):
                raise WinBiapUnsupportedPage("browser_verification_required")
        if landing_html is None:
            landing_html, landing_url = await self.async_login()
        account_url = self._account_url or landing_url
        html = landing_html

        if account_url != landing_url:
            try:
                _LOGGER.debug("WinBIAP request started: account_page")
                html, account_url = await self._request("GET", account_url)
            except (ClientError, TimeoutError, UnicodeError) as err:
                _LOGGER.warning(
                    "WinBIAP request failed at account_page: %s", type(err).__name__
                )
                raise WinBiapCannotConnect("request_failed") from None
            if page_is_login(html, account_url):
                _LOGGER.warning("WinBIAP account page redirected to login")
                self._account_url = None
                raise WinBiapCannotConnect(
                    "account_session_expired", category="session_expired"
                )

        loans = parse_loans(html, account_url)
        page_text = _tree(html).text
        empty_account = bool(
            re.search(
                r"(?:keine\s+(?:ausleihen|medien)|nothing\s+borrowed|no\s+loans)",
                page_text,
                re.IGNORECASE,
            )
        )
        if not loans and not empty_account:
            _LOGGER.warning(
                "WinBIAP account page is unsupported: no loans or empty marker"
            )
            raise WinBiapUnsupportedPage(
                "The account page was reached, but its loan layout is not supported"
            )

        _LOGGER.debug("WinBIAP account page parsed successfully")

        library_name = None
        root = _tree(html)
        for image in root.descendants("img"):
            if "logo" in image.attrs.get("src", "").casefold():
                library_name = image.attrs.get("alt") or None
                break
        from .account_features import account_link, parse_fees, parse_reservations

        reservations = None
        if link := account_link(html, account_url, "reservations.aspx"):
            try:
                page, page_url = await self._request("GET", link)
                if not page_is_login(page, page_url):
                    reservations = parse_reservations(page, page_url)
            except (
                ClientError,
                TimeoutError,
                UnicodeError,
                ValueError,
                WinBiapUnsupportedPage,
                WinBiapCannotConnect,
            ):
                _LOGGER.debug("WinBIAP reservations unavailable")
        fees = None
        if link := account_link(html, account_url, "charges.aspx"):
            try:
                page, page_url = await self._request("GET", link)
                if not page_is_login(page, page_url):
                    fees = parse_fees(page)
            except (
                ClientError,
                TimeoutError,
                UnicodeError,
                ValueError,
                WinBiapUnsupportedPage,
                WinBiapCannotConnect,
            ):
                _LOGGER.debug("WinBIAP fees unavailable")
        wishlist = None
        if link := account_link(html, account_url, "favorites.aspx"):
            try:
                async with asyncio.timeout(45):
                    wishlist = await self._async_get_wishlist(link)
            except (
                ClientError,
                TimeoutError,
                UnicodeError,
                ValueError,
                WinBiapUnsupportedPage,
                WinBiapCannotConnect,
            ):
                _LOGGER.debug("WinBIAP wishlist unavailable")
        return WinBiapAccount(
            wishlist=wishlist,
            loans=loans,
            library_name=library_name,
            reservations=reservations,
            fees=fees,
        )
