"""The http namespace: request builders, client, and responses."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .options import reject_unknown_options

if TYPE_CHECKING:
    from urllib.request import Request

    from .runtime import Session


HTTP_REQUEST_OPTIONS = ("headers", "body", "json", "form", "timeout")


class HttpNamespace:
    def __init__(self, session: Session) -> None:
        self._session = session

    def request(
        self, method: str, url: str, options: dict[str, Any] | None = None
    ) -> HttpRequestBuilder:
        return HttpRequestBuilder(self._session, method.upper(), url, options or {})

    def get(
        self, url: str, options: dict[str, Any] | None = None
    ) -> HttpRequestBuilder:
        return self.request("GET", url, options)

    def post(
        self, url: str, options: dict[str, Any] | None = None
    ) -> HttpRequestBuilder:
        return self.request("POST", url, options)

    def put(
        self, url: str, options: dict[str, Any] | None = None
    ) -> HttpRequestBuilder:
        return self.request("PUT", url, options)

    def patch(
        self, url: str, options: dict[str, Any] | None = None
    ) -> HttpRequestBuilder:
        return self.request("PATCH", url, options)

    def delete(
        self, url: str, options: dict[str, Any] | None = None
    ) -> HttpRequestBuilder:
        return self.request("DELETE", url, options)

    def head(
        self, url: str, options: dict[str, Any] | None = None
    ) -> HttpRequestBuilder:
        return self.request("HEAD", url, options)

    def session(self, options: dict[str, Any] | None = None) -> HttpClient:
        return HttpClient.from_options(self._session, options or {})


@dataclass(frozen=True)
class HttpClient:
    session: Session
    base_url: str | None
    headers: dict[str, str]

    @classmethod
    def from_options(cls, session: Session, options: dict[str, Any]) -> HttpClient:
        reject_unknown_options("http.session", options, ("base_url", "headers"))
        headers = {
            str(key): str(value) for key, value in options.get("headers", {}).items()
        }
        base_url = options.get("base_url")
        return cls(session, str(base_url) if base_url is not None else None, headers)

    def request(
        self, method: str, url: str, options: dict[str, Any] | None = None
    ) -> HttpRequestBuilder:
        merged = merge_http_options(self.headers, options or {})
        return HttpRequestBuilder(
            self.session, method.upper(), join_base_url(self.base_url, url), merged
        )

    def get(
        self, url: str, options: dict[str, Any] | None = None
    ) -> HttpRequestBuilder:
        return self.request("GET", url, options)

    def post(
        self, url: str, options: dict[str, Any] | None = None
    ) -> HttpRequestBuilder:
        return self.request("POST", url, options)

    def put(
        self, url: str, options: dict[str, Any] | None = None
    ) -> HttpRequestBuilder:
        return self.request("PUT", url, options)

    def patch(
        self, url: str, options: dict[str, Any] | None = None
    ) -> HttpRequestBuilder:
        return self.request("PATCH", url, options)

    def delete(
        self, url: str, options: dict[str, Any] | None = None
    ) -> HttpRequestBuilder:
        return self.request("DELETE", url, options)

    def head(
        self, url: str, options: dict[str, Any] | None = None
    ) -> HttpRequestBuilder:
        return self.request("HEAD", url, options)


def merge_http_options(
    default_headers: dict[str, str], options: dict[str, Any]
) -> dict[str, Any]:
    merged = dict(options)
    request_headers = {
        str(key): str(value) for key, value in options.get("headers", {}).items()
    }
    merged["headers"] = {**default_headers, **request_headers}
    return merged


def join_base_url(base_url: str | None, url: str) -> str:
    if base_url is None or urllib.parse.urlparse(url).scheme:
        return url
    return urllib.parse.urljoin(base_url.rstrip("/") + "/", url.lstrip("/"))


@dataclass(frozen=True)
class HttpRequestBuilder:
    session: Session
    method: str
    url: str
    options: dict[str, Any]

    def __post_init__(self) -> None:
        reject_unknown_options("http", self.options, HTTP_REQUEST_OPTIONS)

    def run(self) -> HttpResponse:
        self.session.require_approval(
            "http.request",
            f"{self.method} {self.url}",
            {"method": self.method, "url": self.url},
        )
        from urllib.request import urlopen

        request = build_url_request(self.method, self.url, self.options)
        try:
            with urlopen(request, timeout=self.options.get("timeout")) as response:
                return http_response_from(
                    response.status, response.headers.items(), response.read()
                )
        except urllib.error.HTTPError as error:
            return http_response_from(error.code, error.headers.items(), error.read())

    def text(self) -> str:
        return self.run().text()

    def json(self) -> Any:
        return self.run().json()

    def bytes(self) -> bytes:
        return self.run().body

    def to_file(self, path: str | os.PathLike[str]) -> str:
        response = self.run()
        target = self._resolve(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(response.body)
        return str(target)

    def _resolve(self, path: str | os.PathLike[str]) -> Path:
        candidate = Path(path).expanduser()
        if not candidate.is_absolute():
            candidate = self.session.cwd / candidate
        return candidate.resolve()


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: bytes

    def text(self) -> str:
        return self.body.decode()

    def json(self) -> Any:
        return json.loads(self.text())


def build_url_request(method: str, url: str, options: dict[str, Any]) -> Request:
    from urllib.request import Request

    headers = {
        str(key): str(value) for key, value in options.get("headers", {}).items()
    }
    data = encode_request_body(options, headers)
    return Request(url, data=data, headers=headers, method=method)


def encode_request_body(
    options: dict[str, Any], headers: dict[str, str]
) -> bytes | None:
    if "json" in options:
        headers.setdefault("Content-Type", "application/json")
        return json.dumps(options["json"]).encode()
    if "form" in options:
        headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
        return urllib.parse.urlencode(options["form"]).encode()
    if "body" in options:
        body = options["body"]
        return body if isinstance(body, bytes) else str(body).encode()
    return None


def http_response_from(status: int, headers: Any, body: bytes) -> HttpResponse:
    return HttpResponse(
        status=status,
        headers={str(key): str(value) for key, value in headers},
        body=body,
    )

