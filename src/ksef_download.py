#!/usr/bin/env python3
"""Pobiera faktury zakupowe z KSeF do plików XML (tylko odczyt)."""

import base64
import hashlib
import http.client
import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Iterator, List, Tuple

from cryptography import x509
from cryptography.hazmat.primitives import hashes, padding as block_padding
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

KSEF_URL = 'https://api.ksef.mf.gov.pl/v2'
USLUGA_W_PEKU_KLUCZY = 'remanent-ksef'
MAKS_OKRES_DNI = 90
ROZMIAR_STRONY = 250
# Limity KSeF: 16 faktur na minutę i 64 na godzinę.
PRZERWA_MIEDZY_FAKTURAMI = 4
MAKS_CZEKANIE = 2 * 60 * 60
PRZERWY_PO_BLEDZIE = (5, 15, 30, 60)
# Od tylu brakujących faktur w okresie szybsza jest jedna paczka niż pobieranie pojedynczo.
EKSPORT_OD_LICZBY_FAKTUR = 20
PRZERWA_MIEDZY_STATUSAMI = 10
MAKS_SPRAWDZEN_EKSPORTU = 360


class KsefError(Exception):
    pass


def sha256(data: bytes) -> str:
    return base64.b64encode(hashlib.sha256(data).digest()).decode()


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value)


def date_windows(start: date, end: date) -> Iterator[Tuple[date, date]]:
    while start <= end:
        window_end = min(start + timedelta(days=MAKS_OKRES_DNI), end)
        yield start, window_end
        start = window_end + timedelta(days=1)


def purchase_filters(start: date, end: date) -> dict:
    return {
        'subjectType': 'Subject2',
        'dateRange': {'dateType': 'Issue', 'from': f'{start}T00:00:00', 'to': f'{end}T23:59:59'},
    }


def decrypt_part(data: bytes, key: bytes, iv: bytes) -> bytes:
    decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    unpadder = block_padding.PKCS7(128).unpadder()
    return unpadder.update(decryptor.update(data) + decryptor.finalize()) + unpadder.finalize()


class KsefClient:
    def __init__(self, nip: str, token: str, url: str = KSEF_URL, sleep=time.sleep):
        self.nip = nip
        self._token = token
        self._url = url
        self._sleep = sleep
        self._access: Dict[str, str] = {}
        self._refresh: Dict[str, str] = {}

    def _send(self, request: urllib.request.Request, step: str, timeout: int = 60, retry: bool = True) -> bytes:
        for pause in (*PRZERWY_PO_BLEDZIE, None) if retry else (None,):
            try:
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    return response.read()
            except urllib.error.HTTPError:
                raise
            except (OSError, http.client.HTTPException) as error:
                reason = getattr(error, 'reason', error)
                if pause is None:
                    raise KsefError(f'Brak połączenia z KSeF ({step}): {reason}') from None
                print(f'  Brak połączenia ({step}): {reason}. Ponawiam za {pause} s')
                self._sleep(pause)

    def _request(self, method: str, path: str, bearer: str = '', body: dict = None, retry: bool = True) -> bytes:
        headers = {'Accept': '*/*', 'X-Error-Format': 'problem-details'}
        data = b'' if method == 'POST' else None
        if body is not None:
            headers['Content-Type'] = 'application/json'
            data = json.dumps(body).encode()
        if bearer:
            headers['Authorization'] = f'Bearer {bearer}'

        while True:
            request = urllib.request.Request(self._url + path, data=data, headers=headers, method=method)
            try:
                return self._send(request, f'{method} {path}', retry=retry)
            except urllib.error.HTTPError as error:
                message = error.read().decode('utf-8', 'replace')[:500]
                wait = int(error.headers.get('Retry-After') or 60)
                if error.code != 429 or wait > MAKS_CZEKANIE:
                    raise KsefError(f"KSeF odpowiedział błędem {error.code} ({method} {path}): {message}") from None
                print(f"  Limit KSeF, czekam {wait} s (można przerwać Ctrl+C i dokończyć później)")
                self._sleep(wait)

    def _json(self, method: str, path: str, bearer: str = '', body: dict = None) -> dict:
        return json.loads(self._request(method, path, bearer, body))

    def _encrypt(self, data: bytes, usage: str) -> Tuple[str, str]:
        """Szyfruje dane kluczem publicznym KSeF. Zwraca wynik w Base64 i identyfikator klucza."""
        now = datetime.now(timezone.utc)
        keys = [key for key in self._json('GET', '/security/public-key-certificates')
                if usage in key['usage'] and parse_time(key['validFrom']) <= now < parse_time(key['validTo'])]
        if not keys:
            raise KsefError(f'KSeF nie podał ważnego klucza publicznego ({usage})')
        key = max(keys, key=lambda k: parse_time(k['validFrom']))
        certificate = x509.load_der_x509_certificate(base64.b64decode(key['certificate']))
        encrypted = certificate.public_key().encrypt(
            data, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
        return base64.b64encode(encrypted).decode(), key['publicKeyId']

    def login(self):
        challenge = self._json('POST', '/auth/challenge')
        encrypted_token, key_id = self._encrypt(f"{self._token}|{challenge['timestampMs']}".encode(), 'KsefTokenEncryption')
        started = self._json('POST', '/auth/ksef-token', body={
            'challenge': challenge['challenge'],
            'contextIdentifier': {'type': 'Nip', 'value': self.nip},
            'encryptedToken': encrypted_token,
            'publicKeyId': key_id,
        })
        bearer = started['authenticationToken']['token']
        for _ in range(60):
            status = self._json('GET', f"/auth/rev2/{started['referenceNumber']}", bearer)['status']
            if status['code'] != 100:
                break
            self._sleep(1)
        if status['code'] != 200:
            details = ', '.join(status.get('details') or [])
            raise KsefError(f"Logowanie nieudane: {status['description']} {details}".strip())

        tokens = self._json('POST', '/auth/token/redeem', bearer)
        self._access, self._refresh = tokens['accessToken'], tokens['refreshToken']

    def logout(self):
        """Kończy sesję. Nieudane wylogowanie nie może przykryć właściwego błędu, a sesja i tak wygasa sama."""
        try:
            self._request('DELETE', '/auth/sessions/current', self._refresh['token'], retry=False)
        except KsefError as error:
            print(f'  Nie udało się zakończyć sesji: {error}')

    def _bearer(self) -> str:
        if parse_time(self._access['validUntil']) - datetime.now(timezone.utc) < timedelta(minutes=1):
            self._access = self._json('POST', '/auth/token/refresh', self._refresh['token'])['accessToken']
        return self._access['token']

    def purchase_invoices(self, start: date, end: date) -> List[dict]:
        found = {}
        for window_start, window_end in date_windows(start, end):
            filters = purchase_filters(window_start, window_end)
            page = 0
            while True:
                path = f'/invoices/query/metadata?sortOrder=Asc&pageOffset={page}&pageSize={ROZMIAR_STRONY}'
                result = self._json('POST', path, self._bearer(), filters)
                found.update({invoice['ksefNumber']: invoice for invoice in result['invoices']})
                if result['isTruncated']:
                    raise KsefError(f'Ponad 10 000 faktur między {window_start} a {window_end}')
                if not result['hasMore']:
                    break
                page += 1
        return list(found.values())

    def download(self, invoice: dict) -> bytes:
        return self._request('GET', f"/invoices/ksef/{invoice['ksefNumber']}", self._bearer())

    def export(self, start: date, end: date) -> Dict[str, bytes]:
        """Zamawia paczkę faktur z okresu, czeka na nią i zwraca pliki XML według numeru KSeF."""
        key, iv = os.urandom(32), os.urandom(16)
        encrypted_key, key_id = self._encrypt(key, 'SymmetricKeyEncryption')
        reference = self._json('POST', '/invoices/exports', self._bearer(), {
            'encryption': {
                'encryptedSymmetricKey': encrypted_key,
                'initializationVector': base64.b64encode(iv).decode(),
                'publicKeyId': key_id,
            },
            'filters': purchase_filters(start, end),
            'compressionType': 'Zip',
        })['referenceNumber']

        for _ in range(MAKS_SPRAWDZEN_EKSPORTU):
            export = self._json('GET', f'/invoices/exports/{reference}', self._bearer())
            status = export['status']
            if status['code'] != 100:
                break
            self._sleep(PRZERWA_MIEDZY_STATUSAMI)
        if status['code'] == 100:
            raise KsefError('KSeF wciąż przygotowuje paczkę. Spróbuj ponownie później')
        if status['code'] != 200:
            details = ', '.join(status.get('details') or [])
            raise KsefError(f"Eksport nieudany: {status['description']} {details}".strip())

        archive = b''
        for part in sorted(export['package']['parts'], key=lambda p: p['ordinalNumber']):
            encrypted = self._download_part(part)
            if sha256(encrypted) != part['encryptedPartHash']:
                raise KsefError(f"Paczka {part['partName']} pobrała się z błędem (inny skrót SHA-256)")
            archive += decrypt_part(encrypted, key, iv)
        if not archive:
            return {}
        with zipfile.ZipFile(io.BytesIO(archive)) as package:
            return {name.removesuffix('.xml'): package.read(name) for name in package.namelist() if name.endswith('.xml')}

    def _download_part(self, part: dict) -> bytes:
        # Adres paczki sam daje do niej dostęp, więc nie dostaje tokena i nie trafia do komunikatów.
        try:
            request = urllib.request.Request(part['url'], method=part['method'])
            return self._send(request, f"paczka {part['partName']}", timeout=300)
        except urllib.error.HTTPError as error:
            raise KsefError(f"Nie udało się pobrać paczki {part['partName']}: błąd {error.code}") from None


def save_invoice(folder: Path, invoice: dict, xml: bytes):
    if sha256(xml) != invoice['invoiceHash']:
        raise KsefError(f"Faktura {invoice['ksefNumber']} pobrała się z błędem (inny skrót SHA-256)")
    (folder / f"{invoice['ksefNumber']}.xml").write_bytes(xml)


def download_new_invoices(client: KsefClient, folder: Path, start: date, end: date, sleep=time.sleep) -> int:
    invoices = client.purchase_invoices(start, end)
    for invoice in invoices:
        if not re.fullmatch(r'[0-9A-Za-z-]+', invoice['ksefNumber']):
            raise KsefError(f"Niepoprawny numer KSeF: {invoice['ksefNumber']}")

    folder.mkdir(parents=True, exist_ok=True)

    def missing_between(first: date, last: date) -> List[dict]:
        return [i for i in invoices if first <= date.fromisoformat(i['issueDate']) <= last
                and not (folder / f"{i['ksefNumber']}.xml").exists()]

    to_download = len(missing_between(start, end))
    print(f"Faktury zakupowe w KSeF: {len(invoices)}, do pobrania: {to_download}")

    for first, last in date_windows(start, end):
        missing = missing_between(first, last)
        if len(missing) < EKSPORT_OD_LICZBY_FAKTUR:
            continue
        print(f"  Paczka {first:%d-%m-%Y} – {last:%d-%m-%Y}: {len(missing)} faktur, czekam na KSeF...")
        exported = client.export(first, last)
        for invoice in missing:
            if invoice['ksefNumber'] in exported:
                save_invoice(folder, invoice, exported[invoice['ksefNumber']])

    missing = missing_between(start, end)
    for index, invoice in enumerate(missing, start=1):
        if index > 1:
            sleep(PRZERWA_MIEDZY_FAKTURAMI)
        save_invoice(folder, invoice, client.download(invoice))
        print(f"  {index}/{len(missing)} {invoice['issueDate']} {invoice['seller'].get('name') or invoice['seller']['nip']}")
    return to_download


def read_keychain() -> Tuple[str, str]:
    """Zwraca NIP i token zapisane w Pęku kluczy macOS."""
    command = ['security', 'find-generic-password', '-s', USLUGA_W_PEKU_KLUCZY]
    entry = subprocess.run(command, capture_output=True, text=True)
    nip = re.search(r'"acct"<blob>="(\d{10})"', entry.stdout)
    if entry.returncode or not nip:
        raise KsefError('Brak tokena KSeF w Pęku kluczy. Zapisz go poleceniem:\n'
                        f'security add-generic-password -U -s {USLUGA_W_PEKU_KLUCZY} -a TWOJ_NIP -w')
    token = subprocess.run([*command, '-w'], capture_output=True, text=True, check=True).stdout.strip()
    return nip.group(1), token


def main(year: str):
    start, end = date(int(year), 1, 1), min(date(int(year), 12, 31), date.today())
    client = KsefClient(*read_keychain())
    client.login()
    try:
        folder = Path(__file__).parent.parent / year / 'ksef' / 'faktury'
        count = download_new_invoices(client, folder, start, end)
    finally:
        client.logout()
    print(f"✓ Pobrano {count} nowych faktur. Następny krok: uv run python src/ksef_import.py {year}")


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit('Użycie: uv run python src/ksef_download.py <rok>')
    try:
        main(sys.argv[1])
    except KsefError as error:
        sys.exit(f"❌ {error}")
    except KeyboardInterrupt:
        sys.exit('\nPrzerwano. Pobrane faktury zostają, kolejne uruchomienie pobierze resztę.')
