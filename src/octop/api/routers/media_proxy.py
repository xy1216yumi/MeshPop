"""Media proxy — stream remote 3D / video assets back through our own origin.

Chat agents often answer with a bare ``http://host/static/xxx.glb`` link. The
dashboard can render those inline with ``<model-viewer>`` / ``<video>``, but the
asset host usually serves no ``Access-Control-Allow-Origin`` header (and may not
even be reachable from a browser behind another network). Routing the bytes
through this endpoint makes the URL same-origin for the dashboard.

Only plain ``http(s)`` targets are accepted; loopback hosts are refused so this
cannot be turned into a localhost probe.
"""

from __future__ import annotations

import ipaddress
import logging
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from octop.api.deps import current_user
from octop.infra.errors import ErrorCode, OctopError

logger = logging.getLogger(__name__)

router = APIRouter()

# Passed through when the upstream supplies them; everything else is rebuilt.
# ``content-length`` is deliberately excluded: httpx transparently decodes a
# gzip/br body, so the upstream length would no longer match the bytes we send
# (uvicorn then fails with "Response content longer than Content-Length").
_FORWARDED_RESPONSE_HEADERS = (
    "content-type",
    "content-range",
    "accept-ranges",
    "last-modified",
    "etag",
)

_EXTENSION_MEDIA_TYPES = {
    "glb": "model/gltf-binary",
    "gltf": "model/gltf+json",
    "mp4": "video/mp4",
    "m4v": "video/mp4",
    "mov": "video/quicktime",
    "webm": "video/webm",
    "ogv": "video/ogg",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "gif": "image/gif",
}

# Upstream actors may sit on the LAN, so private ranges are allowed; only
# loopback / link-local targets are refused (they would probe this machine).
_BLOCKED_HOSTNAMES = {"localhost", "localhost.localdomain", "ip6-localhost"}


def _validate_target(raw: str) -> str:
    """Return the normalised URL or raise a 4xx OctopError."""
    target = (raw or "").strip()
    if not target:
        raise OctopError(ErrorCode.RESOURCE_NOT_ALLOWED, "url is required")
    try:
        parts = urlsplit(target)
    except ValueError as exc:  # pragma: no cover - malformed input
        raise OctopError(ErrorCode.RESOURCE_NOT_ALLOWED, "invalid url") from exc
    if parts.scheme not in {"http", "https"}:
        raise OctopError(ErrorCode.RESOURCE_NOT_ALLOWED, "only http(s) urls are supported")
    host = (parts.hostname or "").lower()
    if not host:
        raise OctopError(ErrorCode.RESOURCE_NOT_ALLOWED, "url has no host")
    if host in _BLOCKED_HOSTNAMES:
        raise OctopError(
            ErrorCode.RESOURCE_NOT_ALLOWED, "loopback targets are not allowed"
        )
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        addr = None
    if addr is not None and (addr.is_loopback or addr.is_link_local):
        raise OctopError(
            ErrorCode.RESOURCE_NOT_ALLOWED, "loopback targets are not allowed"
        )
    return target


def _guess_media_type(target: str, upstream: httpx.Response) -> str:
    declared = (upstream.headers.get("content-type") or "").split(";")[0].strip()
    if declared and declared != "application/octet-stream":
        return declared
    ext = urlsplit(target).path.rsplit(".", 1)[-1].lower()
    return _EXTENSION_MEDIA_TYPES.get(ext, declared or "application/octet-stream")


@router.get("/media/proxy", summary="Proxy a remote media asset inline")
async def proxy_media(
    url: str = Query(..., description="Absolute http(s) URL of a 3D / video asset"),
    user: Any = Depends(current_user),
) -> StreamingResponse:
    """Stream a remote model / video so the dashboard can preview it in place."""
    target = _validate_target(url)
    client = httpx.AsyncClient(
        timeout=httpx.Timeout(connect=10.0, read=180.0, write=60.0, pool=10.0),
        follow_redirects=False,
    )
    try:
        request = client.build_request(
            "GET",
            target,
            headers={
                "User-Agent": "MeshPop-MediaProxy/1.0",
                "Accept": "*/*",
                "Accept-Encoding": "identity",
            },
        )
        upstream = await client.send(request, stream=True)
    except httpx.HTTPError as exc:
        await client.aclose()
        logger.info("media proxy failed url=%s err=%s", target, exc)
        raise OctopError(
            ErrorCode.NETWORK_ERROR, f"媒体源不可用: {type(exc).__name__}"
        ) from exc

    if upstream.status_code >= 400:
        status = upstream.status_code
        await upstream.aclose()
        await client.aclose()
        logger.info("media proxy upstream %s url=%s", status, target)
        raise OctopError(ErrorCode.NOT_FOUND, f"媒体源返回 {status}")

    headers: dict[str, str] = {"Content-Disposition": "inline"}
    for name in _FORWARDED_RESPONSE_HEADERS:
        value = upstream.headers.get(name)
        if value:
            headers[name] = value
    headers["X-Content-Type-Options"] = "nosniff"
    # Proxied assets map a stable filename to regenerated/recompressed bytes;
    # never let the browser or SW pin a stale copy.
    headers["Cache-Control"] = "no-store"
    media_type = _guess_media_type(target, upstream)

    async def _body() -> AsyncIterator[bytes]:
        async for chunk in upstream.aiter_bytes():
            yield chunk

    async def _cleanup() -> None:
        await upstream.aclose()
        await client.aclose()

    return StreamingResponse(
        _body(),
        status_code=upstream.status_code,
        media_type=media_type,
        headers=headers,
        background=BackgroundTask(_cleanup),
    )
