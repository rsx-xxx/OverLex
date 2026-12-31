"""Stable upgrades via the project's GitHub Releases."""
import hashlib
import json
from pathlib import Path
import re
import ssl
import tempfile
from urllib.request import urlopen

import truststore

REPO = "rsx-xxx/OverLex"
NAME = "OverLex-Setup.exe"
MAC_NAME = "OverLex.dmg"
LIMIT = 512 * 1024 * 1024


def version(tag):
    if re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        return tuple(map(int, tag[1:].split(".")))
    return ()


def select(releases, current, name=NAME):
    candidates = [r for r in releases if not r["draft"] and not r["prerelease"]
                  and version(r["tag_name"]) > version(current)]
    if not candidates:
        return None
    release = max(candidates, key=lambda r: version(r["tag_name"]))
    tag = release["tag_name"]
    url = f"https://github.com/{REPO}/releases/download/{tag}/{name}"
    for asset in release["assets"]:
        if (asset["name"] == name and asset["browser_download_url"] == url
                and 0 < asset["size"] <= LIMIT
                and re.fullmatch("sha256:[0-9a-f]{64}", asset.get("digest") or "")):
            return tag, url, asset["size"], asset["digest"][7:]
    raise ValueError(f"No verifiable installer for {tag}")


def check(current, name=NAME):
    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    with urlopen(f"https://api.github.com/repos/{REPO}/releases?per_page=100",
                 timeout=15, context=context) as response:
        return select(json.load(response), current, name)


def download(update):
    tag, url, size, digest = update
    name = url.rsplit("/", 1)[-1]
    if name not in (NAME, MAC_NAME) or url != f"https://github.com/{REPO}/releases/download/{tag}/{name}":
        raise ValueError("Unexpected installer URL")
    folder = Path(tempfile.mkdtemp(prefix="OverLex-"))
    target = folder / name
    try:
        checksum = hashlib.sha256()
        context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        with urlopen(url, timeout=45, context=context) as response, target.open("xb") as out:
            while chunk := response.read(256 * 1024):
                if out.tell() + len(chunk) > size:
                    raise ValueError("Oversized installer")
                checksum.update(chunk)
                out.write(chunk)
            if out.tell() != size or checksum.hexdigest() != digest:
                raise ValueError("Installer verification failed")
        return target
    except Exception:
        target.unlink(missing_ok=True)
        folder.rmdir()
        raise
