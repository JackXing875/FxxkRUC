"""人大自助页 Portal.loginAccount 的请求格式。只生成本次挑战的参数。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import struct

_ALPHABET = bytes.maketrans(
    b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/",
    b"LVoJPiCN2R8G90yg+hmFHuacZ1OWMnrsSTXkYpUq/3dlbfKwv6xztjI7DeBE45QA",
)
_MASK = 0xFFFFFFFF


def _words(text: str) -> list[int]:
    # Portal.js 按 JavaScript 的 UTF-16 代码单元移位，不能直接打包成 UTF-8。
    units = text.encode("utf-16-le")
    words = [0] * ((len(units) + 7) // 8)
    for i, (unit,) in enumerate(struct.iter_unpack("<H", units)):
        words[i // 4] |= (unit << (8 * (i % 4))) & _MASK
    return words


def _info(fields: dict[str, str], challenge: str) -> str:
    raw = json.dumps(fields, ensure_ascii=False, separators=(",", ":"))
    words = [*_words(raw), len(raw.encode("utf-16-le")) // 2]
    key = _words(challenge)
    previous = words[-1]
    total = 0
    for _ in range(6 + 52 // len(words)):
        total = (total + 0x9E3779B9) & _MASK
        offset = (total >> 2) & 3
        for i, value in enumerate(words):
            following = words[(i + 1) % len(words)]
            step = (previous >> 5) ^ (following << 2)
            step += (following >> 3) ^ (previous << 4) ^ total ^ following
            step += key[(i & 3) ^ offset] ^ previous
            previous = words[i] = (value + step) & _MASK
    encoded = struct.pack(f"<{len(words)}I", *words)
    return "{SRBX1}" + base64.b64encode(encoded).translate(_ALPHABET).decode("ascii")


def login_params(username: str, password: str, ip: str, challenge: str) -> dict[str, str]:
    """字段的顺序、类型及摘要格式由学校的 SRun 入口规定，与本机密码存储无关。"""
    ac_id = "1"
    digest = hmac.digest(challenge.encode(), password.encode(), "md5").hex()
    info = _info(
        {
            "username": username,
            "password": password,
            "ip": ip,
            "acid": ac_id,
            "enc_ver": "srun_bx1",
        },
        challenge,
    )
    fields = [username, digest, ac_id, ip, "200", "1", info]
    signed = "".join(challenge + field for field in fields)
    return {
        "action": "login",
        "username": username,
        "password": "{MD5}" + digest,
        "ac_id": ac_id,
        "ip": ip,
        "chksum": hashlib.sha1(signed.encode(), usedforsecurity=False).hexdigest(),
        "info": info,
        "n": "200",
        "type": "1",
        "os": "Windows 10",
        "name": "Windows",
        "double_stack": "0",
    }
