"""密码散列与 JWT 签发（负责人：甲）。

JWT 的 claims 必须满足 OCR 模块的强制要求：sub / exp / iat / iss / aud（契约 C1）。
密码使用标准库 PBKDF2-HMAC-SHA256，避免额外依赖；生产环境可替换为 argon2/bcrypt。
"""
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import os

import jwt

PBKDF2_ROUNDS = 200_000


def now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def hash_password(plain: str) -> str:
    # 为每次设置密码生成独立的盐；校验时要用保存的盐和迭代次数重新计算。
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", plain.encode("utf-8"), salt, PBKDF2_ROUNDS)
    return f"pbkdf2_sha256${PBKDF2_ROUNDS}${salt.hex()}${digest.hex()}"


def verify_password(plain: str, stored: str) -> bool:
    try:
        # 存储值包含算法、迭代次数、盐和摘要。只有重新计算的摘要匹配，登录凭据才通过。
        algo, rounds, salt, digest = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        expected = hashlib.pbkdf2_hmac("sha256", plain.encode("utf-8"), bytes.fromhex(salt), int(rounds))
        return hmac.compare_digest(expected.hex(), digest)
    except (ValueError, TypeError):
        return False


def create_access_token(*, user_id: str, role: str, secret: str, issuer: str, audience: str,
                        expire_minutes: int, jti: str | None = None,
                        token_version: int | None = None) -> str:
    if expire_minutes <= 0:
        raise ValueError("expire_minutes must be positive")
    issued = datetime.now(timezone.utc)
    claims = {
        # sub 让身份层能定位账号。角色是签发时的值，受保护路由最终使用用户表中的当前角色。
        "sub": user_id,
        "role": role,
        "iss": issuer,
        "aud": audience,
        "iat": issued,
        "exp": issued + timedelta(minutes=expire_minutes),
    }
    # jti 用于只收回这一枚令牌；tv 用于改密时让同一账号的所有旧版本令牌失效。
    if jti is not None:
        claims["jti"] = jti
    if token_version is not None:
        claims["tv"] = token_version
    return jwt.encode(claims, secret, algorithm="HS256")


def decode_token(token: str, *, secret: str, issuer: str, audience: str) -> dict:
    # 先验证签名及约定的声明，再由调用方查用户状态和吊销记录，决定此次请求是否获准。
    claims = jwt.decode(token, secret, algorithms=["HS256"], issuer=issuer, audience=audience,
                      options={"require": ["sub", "exp", "iat", "iss", "aud", "jti", "tv"]})

    if not isinstance(claims["jti"], str) or not claims["jti"] or type(claims["tv"]) is not int or claims["tv"] < 0:
        raise jwt.InvalidTokenError("Invalid jti/tv claims")
    return claims
