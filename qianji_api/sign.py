"""钱迹请求签名算法（逆向自 Flutter 客户端 app.so）。

签名公式（已对本机账号实测通过，上游不再返回 400404）:

    reqidv2 = MD5(uuid4())
    encreqid = MD5(reqidv2 + "michaeljackson")
    tok      = MD5(reqidv2 + "1172020" + ctrl + encreqid + act)

其中 ctrl / act 就是接口路径的两段（POST /{ctrl}/{act}）。
密码以 MD5(明文) 形式提交，服务端不再做二次散列。
"""

from __future__ import annotations

import hashlib
import uuid

ENCREQID_SALT = "michaeljackson"
TOK_CONSTANT = "1172020"


def md5(text: str) -> str:
    return hashlib.md5(text.encode()).hexdigest()


def generate_sign(ctrl: str, act: str) -> tuple[str, str]:
    """返回 (reqidv2, tok)，分别放进同名请求头。"""
    reqidv2 = md5(str(uuid.uuid4()))
    encreqid = md5(reqidv2 + ENCREQID_SALT)
    tok = md5(reqidv2 + TOK_CONSTANT + ctrl + encreqid + act)
    return reqidv2, tok


def hash_password(plaintext: str) -> str:
    """上游协议要求提交原始 MD5，这是协议约定，不是安全选择。"""
    return md5(plaintext)
