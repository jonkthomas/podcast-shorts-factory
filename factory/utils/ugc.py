"""tryinfer gateway client (ugc-gens /v1) — frontier generative assets, optional.

When UGC_GENS_BASE_URL + UGC_GENS_API_KEY are in .env, the editor's visual
utilities (design scenes, b-roll) try this gateway FIRST and fall back to the
free providers on any failure — so a dead gateway degrades quality, never
breaks a render. Contract matches the other asset utils: return Path|None,
swallow everything.

Gateway API (see ugc-gens repo):
  POST /v1/generate  {endpoint_id, input}        -> 202 {job_id}
  GET  /v1/jobs/{id}                             -> {status, output:{src}, error}
Output URLs are presigned (~11h) — always download immediately, never store.
"""
from __future__ import annotations

import json
import time
import urllib.request
from pathlib import Path

from ..config import cfg

_UA = {"User-Agent": "PodcastShortsFactory/1.0"}


def _base() -> str:
    return (cfg.env("UGC_GENS_BASE_URL", "") or "").strip().rstrip("/")


def _key() -> str:
    return (cfg.env("UGC_GENS_API_KEY", "") or "").strip()


def available() -> bool:
    """Gateway is used only when both env vars are set AND assets.provider
    isn't forced back to 'free' in config.yaml."""
    if cfg.get("assets.provider", "ugc") == "free":
        return False
    return bool(_base() and _key())


def image_endpoint() -> str:
    return f"{cfg.get('assets.image_model', 'seedream-4.5')}/text-to-image"


def _request(url: str, payload: dict | None, timeout: int) -> dict:
    headers = {**_UA, "Authorization": f"Bearer {_key()}"}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def generate(endpoint_id: str, inp: dict, dest: Path,
             timeout: int = 240, poll_s: float = 2.5) -> Path | None:
    """Submit a generation job, poll to completion, download the asset to
    `dest`. Returns dest, or None on any failure/timeout (caller falls back)."""
    if not available():
        return None
    try:
        sub = _request(f"{_base()}/v1/generate", {
            "endpoint_id": endpoint_id, "input": inp}, timeout=30)
        job_id = sub.get("job_id")
        if not job_id:
            return None
        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(poll_s)
            job = _request(f"{_base()}/v1/jobs/{job_id}", None, timeout=15)
            status = job.get("status")
            if status == "failed":
                return None
            if status == "done":
                src = (job.get("output") or {}).get("src")
                if not src:
                    return None
                req = urllib.request.Request(src, headers=_UA)
                with urllib.request.urlopen(req, timeout=120) as resp:
                    data = resp.read()
                # same sanity gate as the free providers: real, non-trivial file
                if len(data) < 20_000:
                    return None
                dest.write_bytes(data)
                return dest
    except Exception:  # noqa: BLE001 - assets are a bonus, never break renders
        pass
    return None


def gen_image(prompt: str, dest: Path, timeout: int = 180) -> Path | None:
    """Vertical 9:16 image from the configured frontier model. Path|None."""
    return generate(image_endpoint(),
                    {"prompt": prompt, "aspect_ratio": "9:16", "num_images": 1},
                    dest, timeout=timeout)
