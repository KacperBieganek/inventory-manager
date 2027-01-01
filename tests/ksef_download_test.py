"""Testy ksef_download.py na lokalnym, udawanym serwerze KSeF."""
import base64
import hashlib
import io
import json
import threading
import zipfile
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, padding as block_padding, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.x509.oid import NameOID

import ksef_download
from ksef_download import KsefClient, KsefError, date_windows, download_new_invoices

NIP = '1111111111'
TOKEN = 'test-token|nip-1111111111|abc'
TIMESTAMP = 1782000000000


def iso(delta):
    return (datetime.now(timezone.utc) + delta).isoformat()


def sha256(data):
    return base64.b64encode(hashlib.sha256(data).digest()).decode()


def make_certificate():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'test')])
    now = datetime.now(timezone.utc)
    certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                   .serial_number(1).not_valid_before(now).not_valid_after(now + timedelta(days=1))
                   .sign(key, hashes.SHA256()))
    return key, base64.b64encode(certificate.public_bytes(serialization.Encoding.DER)).decode()


class FakeKsef:
    def __init__(self):
        self.key, self.certificate = make_certificate()
        self.invoices = {f'{NIP}-2026010{i}-ABC-0{i}': f'<Faktura nr="{i}"/>'.encode() for i in range(1, 4)}
        self.requests = []
        self.page_size = 2
        self.pending_checks = 1
        self.rate_limited = 0
        self.access_lifetime = timedelta(minutes=15)
        self.corrupt = False
        self.exports = {}
        self.left_out_of_export = set()
        self.export_failure = None
        self.broken_connections = {}

    def decrypt(self, value):
        oaep = padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None)
        return self.key.decrypt(base64.b64decode(value), oaep)

    def make_package(self, encryption):
        """Zwraca zaszyfrowane części paczki ZIP, każdą zaszyfrowaną osobno, jak w KSeF."""
        key, iv = self.decrypt(encryption['encryptedSymmetricKey']), base64.b64decode(encryption['initializationVector'])
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w') as package:
            package.writestr('_metadata.json', '{}')
            for number, xml in self.invoices.items():
                if number not in self.left_out_of_export:
                    package.writestr(f'{number}.xml', xml)
        plain, middle = archive.getvalue(), len(archive.getvalue()) // 2
        parts = []
        for piece in (plain[:middle], plain[middle:]):
            padder, encryptor = block_padding.PKCS7(128).padder(), Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
            parts.append(encryptor.update(padder.update(piece) + padder.finalize()) + encryptor.finalize())
        return parts

    def handle(self, method, path, query, bearer, body):
        self.requests.append((method, path, body))
        if path == '/security/public-key-certificates':
            valid = {'validFrom': iso(-timedelta(days=1)), 'validTo': iso(timedelta(days=1)), 'publicKeyId': 'key'}
            return 200, [
                {**valid, 'certificate': self.certificate, 'usage': ['SymmetricKeyEncryption']},
                {**valid, 'certificate': 'zly', 'usage': ['KsefTokenEncryption'], 'validTo': iso(-timedelta(hours=1))},
                {**valid, 'certificate': self.certificate, 'usage': ['KsefTokenEncryption']},
            ]
        if path == '/auth/challenge':
            return 200, {'challenge': 'wyzwanie', 'timestampMs': TIMESTAMP}
        if path == '/auth/ksef-token':
            decrypted = self.decrypt(body['encryptedToken']).decode()
            self.token_ok = decrypted == f'{TOKEN}|{TIMESTAMP}' and body['challenge'] == 'wyzwanie'
            return 202, {'referenceNumber': 'REF', 'authenticationToken': {'token': 'auth', 'validUntil': iso(timedelta(1))}}
        if path == '/auth/rev2/REF' and bearer == 'auth':
            if self.pending_checks:
                self.pending_checks -= 1
                return 200, {'status': {'code': 100, 'description': 'Uwierzytelnianie w toku'}}
            if not self.token_ok:
                return 200, {'status': {'code': 450, 'description': 'Błędny token', 'details': ['Nieprawidłowy token']}}
            return 200, {'status': {'code': 200, 'description': 'OK'}}
        if path == '/auth/token/redeem' and bearer == 'auth':
            return 200, {'accessToken': {'token': 'access', 'validUntil': iso(self.access_lifetime)},
                         'refreshToken': {'token': 'refresh', 'validUntil': iso(timedelta(days=7))}}
        if path == '/auth/token/refresh' and bearer == 'refresh':
            return 200, {'accessToken': {'token': 'access', 'validUntil': iso(timedelta(minutes=15))}}
        if path == '/auth/sessions/current' and bearer == 'refresh':
            return 204, None
        if path.startswith('/paczka/'):
            assert not bearer
            return 200, b'zepsute' if self.corrupt else self.exports['EXP'][int(path[-1])]
        if bearer != 'access':
            return 401, {'detail': 'brak dostępu'}
        if path == '/invoices/query/metadata':
            start = int(query['pageOffset'][0]) * self.page_size
            numbers = list(self.invoices)
            return 200, {'hasMore': start + self.page_size < len(numbers), 'isTruncated': False, 'invoices': [
                {'ksefNumber': n, 'issueDate': '2026-01-01', 'seller': {'nip': '2222222222', 'name': 'Sklep'},
                 'invoiceHash': sha256(self.invoices[n])}
                for n in numbers[start:start + self.page_size]]}
        if path == '/invoices/exports':
            self.exports['EXP'], self.export_checks = self.make_package(body['encryption']), 2
            return 201, {'referenceNumber': 'EXP'}
        if path == '/invoices/exports/EXP':
            if self.export_failure:
                return 200, {'status': self.export_failure}
            if self.export_checks:
                self.export_checks -= 1
                return 200, {'status': {'code': 100, 'description': 'Eksport faktur w toku'}}
            parts = [{'ordinalNumber': n + 1, 'partName': f'czesc{n + 1}', 'method': 'GET', 'url': f'{self.url}/paczka/{n}',
                      'encryptedPartHash': sha256(part)} for n, part in enumerate(self.exports['EXP'])]
            return 200, {'status': {'code': 200, 'description': 'OK'}, 'package': {'parts': parts[::-1]}}
        if path.startswith('/invoices/ksef/'):
            if self.rate_limited:
                self.rate_limited -= 1
                return 429, {'detail': 'za dużo żądań'}
            return 200, b'zepsute' if self.corrupt else self.invoices[path.rsplit('/', 1)[1]]
        return 404, {'detail': path}


@pytest.fixture
def ksef():
    fake = FakeKsef()

    class Handler(BaseHTTPRequestHandler):
        def respond(self):
            url = urlparse(self.path)
            if fake.broken_connections.get(url.path):
                fake.broken_connections[url.path] -= 1
                self.close_connection = True
                return
            raw = self.rfile.read(int(self.headers.get('Content-Length') or 0))
            bearer = self.headers.get('Authorization', '').removeprefix('Bearer ')
            code, answer = fake.handle(self.command, url.path, parse_qs(url.query), bearer,
                                       json.loads(raw) if raw else None)
            data = answer if isinstance(answer, bytes) else b'' if answer is None else json.dumps(answer).encode()
            self.send_response(code)
            if code == 429:
                self.send_header('Retry-After', '30')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_DELETE = respond

        def log_message(self, *args):
            pass

    server = HTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    fake.url = f'http://127.0.0.1:{server.server_port}'
    yield fake
    server.shutdown()
    server.server_close()


@pytest.fixture
def sleeps():
    return []


@pytest.fixture
def client(ksef, sleeps):
    return KsefClient(NIP, TOKEN, ksef.url, sleeps.append)


def fetch(client, folder):
    return download_new_invoices(client, folder, date(2026, 1, 1), date(2026, 1, 31), sleep=lambda _: None)


def test_downloads_every_page_of_purchase_invoices(ksef, client, tmp_path):
    client.login()
    assert fetch(client, tmp_path) == 3
    assert {f.stem: f.read_bytes() for f in tmp_path.glob('*.xml')} == ksef.invoices
    filters = [body for _, path, body in ksef.requests if path == '/invoices/query/metadata']
    assert {f['subjectType'] for f in filters} == {'Subject2'}


def test_second_run_downloads_only_new_invoices(ksef, client, tmp_path):
    client.login()
    fetch(client, tmp_path)
    ksef.invoices[f'{NIP}-20260109-ABC-09'] = b'<Faktura/>'
    assert fetch(client, tmp_path) == 1


def test_waits_when_rate_limited(ksef, client, sleeps, tmp_path):
    client.login()
    sleeps.clear()
    ksef.rate_limited = 1
    assert fetch(client, tmp_path) == 3
    assert sleeps == [30]


def test_refreshes_expiring_access(ksef, client, tmp_path):
    ksef.access_lifetime = timedelta(seconds=10)
    client.login()
    fetch(client, tmp_path)
    assert [path for _, path, _ in ksef.requests].count('/auth/token/refresh') == 1


def test_damaged_invoice_is_not_saved(ksef, client, tmp_path):
    client.login()
    ksef.corrupt = True
    with pytest.raises(KsefError, match='SHA-256'):
        fetch(client, tmp_path)
    assert not list(tmp_path.glob('*.xml'))


def test_unsafe_invoice_number_is_rejected(ksef, client, tmp_path):
    client.login()
    ksef.invoices = {'../../zle': b'<Faktura/>'}
    with pytest.raises(KsefError, match='Niepoprawny numer'):
        fetch(client, tmp_path)


def test_wrong_token_gives_readable_error_without_the_token(ksef):
    client = KsefClient(NIP, 'zly-token', ksef.url, lambda _: None)
    with pytest.raises(KsefError, match='Nieprawidłowy token') as error:
        client.login()
    assert 'zly-token' not in str(error.value)


@pytest.fixture
def always_export(monkeypatch):
    monkeypatch.setattr(ksef_download, 'EKSPORT_OD_LICZBY_FAKTUR', 1)


def paths(ksef):
    return [path for _, path, _ in ksef.requests]


def test_many_missing_invoices_come_in_one_package(ksef, client, always_export, tmp_path):
    client.login()
    assert fetch(client, tmp_path) == 3
    assert {f.name: f.read_bytes() for f in tmp_path.iterdir()} == {f'{n}.xml': x for n, x in ksef.invoices.items()}
    assert paths(ksef).count('/invoices/exports') == 1
    assert not any(path.startswith('/invoices/ksef/') for path in paths(ksef))


def test_few_missing_invoices_are_downloaded_one_by_one(ksef, client, tmp_path):
    client.login()
    fetch(client, tmp_path)
    assert '/invoices/exports' not in paths(ksef)


def test_nothing_is_exported_when_everything_is_saved(ksef, client, always_export, tmp_path):
    client.login()
    fetch(client, tmp_path)
    assert fetch(client, tmp_path) == 0
    assert paths(ksef).count('/invoices/exports') == 1


def test_invoice_left_out_of_the_package_is_downloaded_separately(ksef, client, always_export, tmp_path):
    left_out = next(iter(ksef.invoices))
    ksef.left_out_of_export = {left_out}
    client.login()
    fetch(client, tmp_path)
    assert (tmp_path / f'{left_out}.xml').read_bytes() == ksef.invoices[left_out]
    assert [path for path in paths(ksef) if path.startswith('/invoices/ksef/')] == [f'/invoices/ksef/{left_out}']


def test_damaged_package_is_not_saved(ksef, client, always_export, tmp_path):
    client.login()
    ksef.corrupt = True
    with pytest.raises(KsefError, match='SHA-256'):
        fetch(client, tmp_path)
    assert not list(tmp_path.iterdir())


def test_failed_export_gives_readable_error(ksef, client, always_export, tmp_path):
    client.login()
    ksef.export_failure = {'code': 550, 'description': 'Operacja anulowana', 'details': ['Spróbuj ponownie']}
    with pytest.raises(KsefError, match='Operacja anulowana Spróbuj ponownie'):
        fetch(client, tmp_path)


@pytest.mark.parametrize('path', ['/auth/challenge', '/invoices/query/metadata', '/paczka/1'])
def test_short_connection_problem_is_retried(ksef, client, always_export, sleeps, tmp_path, path):
    ksef.broken_connections = {path: 2}
    client.login()
    assert fetch(client, tmp_path) == 3
    assert [pause for pause in sleeps if pause in (5, 15)] == [5, 15]


def test_lasting_connection_problem_names_the_step(ksef, client):
    ksef.broken_connections = {'/auth/challenge': 99}
    with pytest.raises(KsefError, match='POST /auth/challenge'):
        client.login()


def test_failed_logout_does_not_hide_the_result(ksef, client, sleeps, capsys):
    client.login()
    sleeps.clear()
    ksef.broken_connections = {'/auth/sessions/current': 99}
    client.logout()
    assert 'Nie udało się zakończyć sesji' in capsys.readouterr().out
    assert not sleeps


def test_logout_ends_the_session(ksef, client):
    client.login()
    client.logout()
    assert ksef.requests[-1][:2] == ('DELETE', '/auth/sessions/current')


def test_date_windows_cover_the_year_within_the_limit():
    windows = list(date_windows(date(2026, 1, 1), date(2026, 12, 31)))
    days = [start + timedelta(days=i) for start, end in windows for i in range((end - start).days + 1)]
    assert days == [date(2026, 1, 1) + timedelta(days=i) for i in range(365)]
    assert all((end - start).days < 100 for start, end in windows)
