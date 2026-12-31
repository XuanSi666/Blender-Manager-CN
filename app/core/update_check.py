"""从 GitHub 检查软件最新版本（仅手动触发，不联网上传任何本地数据）。"""
from __future__ import annotations

import json
import urllib.request

from app.config import APP_VERSION, GITHUB_OWNER, GITHUB_REPO, GITHUB_RELEASES_URL, GITHUB_URL

_API = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}"


def _get_json(url: str, timeout: float):
    request = urllib.request.Request(url, headers={
        "User-Agent": f"BlenderManagerCN/{APP_VERSION}",
        "Accept": "application/vnd.github+json",
    })
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def version_tuple(text: str) -> tuple[int, ...]:
    """把 v2.1.3 这类版本号转成可比较的数字元组。"""
    digits: list[int] = []
    current = ""
    for char in str(text).strip().lstrip("vV"):
        if char.isdigit():
            current += char
        else:
            if current:
                digits.append(int(current))
                current = ""
            if len(digits) >= 4:
                break
    if current:
        digits.append(int(current))
    return tuple(digits)


def check_latest_version(timeout: float = 8.0) -> dict:
    """查询 GitHub 最新发布版本；没有 Release 时回退到最新标签。

    返回 {ok, tag, url, newer, source, message}，网络失败时 ok=False。
    """
    tag = ""
    url = GITHUB_RELEASES_URL
    source = "release"
    try:
        release = _get_json(f"{_API}/releases/latest", timeout)
        tag = str(release.get("tag_name") or "")
        url = str(release.get("html_url") or url)
    except Exception:
        tag = ""
    if not tag:
        source = "tag"
        try:
            tags = _get_json(f"{_API}/tags", timeout)
            if isinstance(tags, list) and tags:
                tag = str(tags[0].get("name") or "")
                url = f"{GITHUB_URL}/tags"
        except Exception as exc:
            return {"ok": False, "tag": "", "url": GITHUB_URL, "newer": False,
                    "source": source, "message": f"连接 GitHub 失败：{exc}"}

    if not tag:
        return {"ok": True, "tag": "", "url": GITHUB_RELEASES_URL, "newer": False,
                "source": source, "message": "GitHub 上暂无发布版本"}

    newer = version_tuple(tag) > version_tuple(APP_VERSION)
    if newer:
        message = f"发现新版本 {tag}"
    else:
        message = f"已是最新版本（{tag}）"
    return {"ok": True, "tag": tag, "url": url, "newer": newer,
            "source": source, "message": message}