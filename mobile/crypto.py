"""Kryptering for mobilsiden og datahvelvet (vault/).

AES-256-GCM med nøkkel fra PBKDF2-SHA256 (310 000 runder) over passordet.
Samme format dekrypteres i nettleseren med WebCrypto (se template.html).
Passordet lagres aldri i repoet: lokalt i data/mobil-passord.txt, i GitHub som secret PORTFOLIO_PASSWORD."""
import base64, json, os
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

ITER = 310_000
b64 = lambda b: base64.b64encode(b).decode()

def key(password, salt):
    return PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=ITER).derive(password.encode())

def encrypt(data: bytes, password: str) -> dict:
    salt, iv = os.urandom(16), os.urandom(12)
    return {'v': 1, 'iter': ITER, 'salt': b64(salt), 'iv': b64(iv), 'ct': b64(AESGCM(key(password, salt)).encrypt(iv, data, None))}

def decrypt(box: dict, password: str) -> bytes:
    d = base64.b64decode
    return AESGCM(key(password, d(box['salt']))).decrypt(d(box['iv']), d(box['ct']), None)

def encrypt_file(src, dst, password):
    with open(src, 'rb') as f:
        box = encrypt(f.read(), password)
    with open(dst, 'w') as f:
        json.dump(box, f)

def decrypt_file(src, dst, password):
    with open(src) as f:
        data = decrypt(json.load(f), password)
    with open(dst, 'wb') as f:
        f.write(data)
