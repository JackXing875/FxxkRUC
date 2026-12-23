import json
from pathlib import Path

import pytest

from ruc_score.client.crypto import encode_conditions, jwt_claims, rsa_encrypt
from ruc_score.errors import LoginFailed

VECTORS = json.loads((Path(__file__).parent / "rsa_vectors.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("password", VECTORS)
def test_rsa_matches_the_script_on_the_login_page(password: str) -> None:
    assert rsa_encrypt(password) == VECTORS[password]


def test_rsa_refuses_what_the_page_cannot_encrypt() -> None:
    with pytest.raises(LoginFailed, match="请改用微信登录"):
        rsa_encrypt("密码")


def test_conditions_are_scrambled_like_the_frontend() -> None:
    # 这串密文来自官网页面发出的真实请求，条件为空时是个常量
    assert encode_conditions({"conditionGroup": [{"link": "and", "condition": []}]}) == (
        "QZDATASOFTJddJJVIJY29uZGl0aW9uR3JvdXAlMjIlM0ElNUIlN0IlMjJsaW5rJTIyJTNBJTIyYW5kJTIyJTJD"
        "JTIyY29uZGl0aW9uJTIyJTNBJTVCJTVEJTdEyTTECTTE"
    )


@pytest.mark.parametrize("token", ["", "abc", "a.b.c", "a.W10.c", "a.eyJl.c"])
def test_unreadable_tokens_have_no_claims(token: str) -> None:
    assert jwt_claims(token) == {}
