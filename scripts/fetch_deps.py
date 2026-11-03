"""Fetch the pinned SQLite JDBC driver with TLS and SHA-256 verification."""

from hashlib import sha256
from pathlib import Path
from urllib.request import urlopen

VERSION = '3.51.1.0'
SHA256 = '29eda0d1e5ab235b0f1baad05c531106c59c4a72c92a51a4b9c1a4e4c84abffe'
URL = f'https://repo.maven.apache.org/maven2/org/xerial/sqlite-jdbc/{VERSION}/sqlite-jdbc-{VERSION}.jar'
TARGET = Path(__file__).resolve().parents[1] / 'build/deps/sqlite-jdbc.jar'


def main():
    if TARGET.exists() and sha256(TARGET.read_bytes()).hexdigest() == SHA256:
        print(f'SQLite JDBC {VERSION}: verified cached artifact')
        return
    with urlopen(URL, timeout=60) as response:
        artifact = response.read()
    if sha256(artifact).hexdigest() != SHA256:
        raise RuntimeError('SQLite JDBC checksum mismatch; refusing to install')
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    temporary = TARGET.with_suffix('.tmp')
    temporary.write_bytes(artifact)
    temporary.replace(TARGET)
    print(f'SQLite JDBC {VERSION}: downloaded and verified')


if __name__ == '__main__':
    main()
