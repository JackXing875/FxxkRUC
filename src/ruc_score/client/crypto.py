"""学校前端用到的两种编码，用纯 Python 复现。"""

from __future__ import annotations

import base64
import json
from typing import Any
from urllib.parse import quote

from ruc_score.errors import LoginFailed

# 统一身份认证登录页 login.js 里写死的公钥
RSA_EXPONENT = 0x10001
RSA_MODULUS = (
    "008aed7e057fe8f14c73550b0e6467b023616ddc8fa91846d2613cdb7f7621e3cada4cd5d812d627af6b87727ade"
    "4e26d26208b7326815941492b2204c3167ab2d53df1e3a2c9153bdb7c8c2e968df97a5e7e01cc410f92c4c2c2fba"
    "529b3ee988ebc1fca99ff5119e036d732c368acf8beba01aa2fdafa45b21e4de4928d0d403"
)


def rsa_encrypt(password: str, modulus: str = RSA_MODULUS) -> str:
    """等价于登录页的 ``RSAUtils.encryptedString``：小端序、零填充、无随机盐。"""
    if not password.isascii():
        raise LoginFailed("密码里有非 ASCII 字符，登录页的加密方式不支持，请改用微信登录")
    n = int(modulus, 16)
    digits = (n.bit_length() + 15) // 16
    chunk = 2 * (digits - 1)
    raw = password.encode()
    blocks = []
    for start in range(0, len(raw), chunk):
        block = int.from_bytes(raw[start : start + chunk], "little")
        cipher = f"{pow(block, RSA_EXPONENT, n):x}"
        blocks.append(cipher.zfill(-(-len(cipher) // 4) * 4))  # JS 按 16 位一组输出
    return " ".join(blocks)


def encode_conditions(conditions: Any) -> str:
    """等价于教务前端的 ``Qz.base64Encrypt``：base64 之后首尾各交换四个字符。"""
    text = json.dumps(conditions, ensure_ascii=False, separators=(",", ":"))
    encoded = list(base64.b64encode(quote(text, safe="!'()*~-._").encode()).decode())
    for i in (1, 3, 5, 7):
        encoded[i], encoded[-i - 1] = encoded[-i - 1], encoded[i]
    return "QZDATASOFT" + "".join(encoded)


def jwt_claims(token: str) -> dict[str, Any]:
    """读出 JWT 载荷。只用来看过期时间，不校验签名；读不出来就返回空字典。"""
    try:
        payload = token.split(".")[1]
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}
