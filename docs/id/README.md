<h1 align="center">PyLeys</h1>

<p align="center">
  <em>Client Python async untuk protokol WhatsApp Web Multi-Device, terinspirasi Baileys.</em>
</p>

<p align="center">
  <a href="../en/README.md">English</a> ·
  <a href="README.md"><b>Bahasa Indonesia</b></a>
</p>

<p align="center">
  <a href="https://pypi.org/project/pyleys"><img src="https://img.shields.io/pypi/v/pyleys.svg?label=PyPI"></a>
  <br>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776ab?style=for-the-badge&logo=python&logoColor=white">
  <img alt="MIT License" src="https://img.shields.io/badge/License-MIT-22c55e?style=for-the-badge">
  <img alt="Actively developed" src="https://img.shields.io/badge/Status-actively%20developed-16a34a?style=for-the-badge">
  <a href="https://github.com/astral-sh/ruff"><img alt="Ruff" src="https://img.shields.io/badge/Style-ruff-261230?style=for-the-badge"></a>
</p>

PyLeys adalah client Python async untuk protokol WhatsApp Web Multi-Device,
terinspirasi Baileys dan berfokus pada API publik serta model event yang luas dan
Pythonic.

## Daftar isi

- [Apa ini](#apa-ini)
- [Kemampuan dan batasan](#kemampuan-dan-batasan)
- [Instalasi](#instalasi)
- [Mulai cepat](#mulai-cepat)
- [Event](#event)
- [Mengirim pesan](#mengirim-pesan)
- [Autentikasi dan cache](#autentikasi-dan-cache)
- [Grup, komunitas, dan panggilan](#grup-komunitas-dan-panggilan)
- [Susunan proyek](#susunan-proyek)
- [Contoh](#contoh)
- [Pengembangan](#pengembangan)
- [Tautan proyek](#tautan-proyek)
- [Kredit](#kredit)

## Apa ini

- Client protokol WebSocket tanpa otomasi browser
- Pairing QR dan nomor telepon dengan penyimpanan sesi multi-device
- API `asyncio` untuk menerima stanza/event dan mengirim pesan
- Dependency runtime minimal: `websockets`, `protobuf`, `cryptography`
- Message builder Pythonic dan payload publik bertipe
- Cache lokal untuk chat, kontak, dan teks pesan

## Kemampuan dan batasan

Yang sudah berfungsi:

- Login sesi MD dan pairing QR
- Reconnect otomatis setelah koneksi transport/server tertutup tak terduga
- Enkripsi/dekripsi Signal E2E untuk 1:1 dan grup
- Pengiriman teks, media, pesan interaktif, poll, lokasi, kontak, reaction, edit, delete, dan pin
- Download/dekripsi media gambar, audio, dokumen, video, dan stiker
- Helper grup, komunitas, newsletter, profil bisnis, katalog, profil, dan app-state
- Metadata kontak/profil dan sinkronisasi riwayat secara best-effort

Batasan penting:

- Waveform voice note dan audio stiker yang kosong dibuat jika FFmpeg tersedia; thumbnail video tetap perlu diberikan dengan `jpeg_thumbnail`
- FFmpeg dan ffprobe adalah tool eksternal opsional untuk normalisasi media keluar; tanpa keduanya, PyLeys mempertahankan penanganan input saat ini
- Sinkronisasi app state bersifat best-effort dan bergantung pada key dari ponsel utama
- Riwayat chat memerlukan permintaan per-chat dengan anchor; ekspor seluruh riwayat dinonaktifkan
- Rich HTML/Rich Response memakai format internal WhatsApp dan **may not work on some devices or WhatsApp versions**
- Perilaku protokol dapat berubah ketika WhatsApp memperbarui layanannya

## Legal dan keamanan

PyLeys tidak berafiliasi dengan WhatsApp atau Meta. Client tidak resmi dapat melanggar
Terms of Service WhatsApp. Anda bertanggung jawab atas kepatuhan dan pencegahan
penyalahgunaan seperti spam atau otomasi tanpa izin.

## Instalasi

Instal dari PyPI:

```bash
python -m pip install pyleys
```

Pasang CLI terminal terpisah untuk wizard setup dan REPL:

```bash
python -m pip install pyleys-cli
```

Contoh `examples/login_qr.py` dan `examples/simple_cli.py` juga dapat merender QR
sebagai teks terminal dan SVG dengan `python -m pip install "pyleys[qrcode]"`.
Extra core `pyleys[all]` memasang seluruh dependency opsional library; extra ini
tidak memasang package CLI yang terpisah.

## Mulai cepat

```python
import asyncio

from pyleys import Devices, SocketConfig, make_wa_client


async def main() -> None:
    client = await make_wa_client(
        auth_folder="./auth",
        config=SocketConfig(browser=Devices.mac_os.chrome(), country_code="ID"),
    )

    async def on_update(update) -> None:
        if update.qr:
            print("QR string:", update.qr)
        if update.connection:
            print("connection:", update.connection)

    async def on_messages(upsert) -> None:
        for message in upsert.messages:
            print(upsert.type, message.key.remote_jid, message.message)

    client.on("connection.update", on_update)
    client.on("messages.upsert", on_messages)
    await client.connect()
    await asyncio.Event().wait()


asyncio.run(main())
```

Untuk pairing nomor telepon, panggil `await client.request_pairing_code(phone_number)`
setelah socket terbuka, lalu masukkan kode di WhatsApp → Perangkat tertaut.

## Event

`messages.upsert` mengirim `MessageUpsert` dengan `type` `"notify"` untuk pesan live
atau `"append"` untuk pesan offline/riwayat. Event lama `message.decrypted` tetap
tersedia.

```python
from pyleys import ConnectionUpdate, MessageUpsert


async def on_messages(event: MessageUpsert) -> None:
    for message in event.messages:
        print(message.key.remote_jid, message.key.id, message.key.from_me)


async def on_connection(event: ConnectionUpdate) -> None:
    print(event.connection, event.qr, event.last_disconnect)


client.on("messages.upsert", on_messages)
client.on("connection.update", on_connection)
```

`MessageUpsert.messages` berisi objek `WAMessage`. `key` adalah `WAMessageKey`;
`message_timestamp` adalah Unix timestamp; `message` adalah protobuf WAProto hasil
dekripsi; dan `push_name` adalah nama tampilan pengirim bila tersedia.
`quoted_message` berisi key, teks, dan protobuf pesan yang dikutip.

`iter_messages()` adalah alternatif async iterator dibanding callback:

```python
incoming = client.iter_messages()  # daftarkan sebelum connect()
await client.connect()

async for batch in incoming:
    for message in batch.messages:
        print(message.key.remote_jid, message.message)
```

## Mengirim pesan

`send_message()` menerima teks atau satu mapping `MessageContent`. Input media dapat
berupa `bytes`, bytes-like, atau `pathlib.Path`.

```python
await client.send_message(jid, {"text": "Halo"})
await client.send_message(jid, {"image": Path("photo.jpg"), "caption": "Hai"})
await client.send_message(jid, {"audio": Path("song.mp3")})
await client.send_message(jid, {"audio": audio_bytes, "ptt": True})
await client.send_message(jid, {"location": {"latitude": -6.2, "longitude": 106.8}})
await client.send_message(
    jid, {"buttons": {"text": "Pilih", "buttons": [{"text": "Ya", "id": "yes"}]}}
)
# Format internal eksperimental: may not work on some devices or WhatsApp versions.
await client.send_message(jid, {"rich_html": {"html": "<b>Halo</b>"}})
```

Untuk balasan interaktif, dengarkan `messages.upsert`;
`extract_message_text(message.message)` mengembalikan teks tombol/list yang dipilih
bila tersedia. Rich HTML dan Rich Response memakai format internal WhatsApp yang
tidak terdokumentasi dan **may not work on some devices or WhatsApp versions**.
JavaScript tidak dijamin berjalan, jadi contoh memakai HTML statis.

### Message builder

`MessageBuilder` dan builder chainable seperti `ButtonMessage`, `ListMessage`, dan
`ImageMessage` menghasilkan mapping biasa yang siap dikirim ke `send_message()`.
Upload media, validasi, dan quote tetap diproses pada jalur pengiriman.

```python
from pyleys import MessageBuilder
from pyleys.messages import ButtonMessage

payload = ButtonMessage().text("Pilih jawaban").button("Ya", "yes").button("Tidak", "no").build()
await client.send_message(jid, payload)

payload = MessageBuilder.image(Path("photo.jpg"), caption="Foto", quoted=incoming)
await client.send_message(jid, payload)
```

Balasan quote menerima `WAMessage`, `QuotedMessage`, atau `WAMessageKey` melalui opsi
umum `quoted=`. Quote tidak diterapkan pada pesan newsletter.

## Autentikasi dan cache

`make_wa_client()` mendukung tiga layout auth:

- `auth_folder`: folder multi-file yang kompatibel dengan Baileys
- `auth_file`: satu file JSON
- `auth_database`: database SQLite

```python
client = await make_wa_client(auth_file="./session.json")
client = await make_wa_client(auth_database="./session.sqlite3")
```

Cache chat tetap terpisah untuk auth folder/JSON dan default-nya berada di
`pyleys.sqlite3` di samping lokasi auth. Auth SQLite dapat berbagi database dengan
cache chat; berikan `store_path` untuk menempatkannya di lokasi lain. Cache menyimpan
metadata chat/kontak dan teks plaintext hasil ekstraksi, bukan protobuf mentah atau
media yang diunduh.

File auth berisi rahasia login. Jaga tetap privat dan jangan masukkan ke version control.

Koneksi yang tertutup tak terduga akan reconnect otomatis secara default. Retry dimulai
setelah satu detik dan backoff hingga 30 detik. `disconnect()` menghentikan retry; set
`SocketConfig(auto_reconnect=False)` untuk menonaktifkannya.

## Grup, komunitas, dan panggilan

```python
community = await client.create_community("Tim", "Pengumuman tim")
groups = await client.fetch_community_groups(community.id)
if groups.linked_groups:
    await client.send_message(groups.linked_groups[0].id, {"text": "Halo komunitas"})
```

Offer panggilan masuk datang sebagai node `stanza.call`. PyLeys mengirim ACK dan
offer receipt protokol secara otomatis; teruskan node offer ke `reject_call()` untuk
menolaknya:

```python
async def reject_incoming_call(stanza) -> None:
    if any(getattr(child, "tag", None) == "offer" for child in (stanza.content or [])):
        await client.reject_call(stanza)


client.on("stanza.call", reject_incoming_call)
```

Pembuatan tautan panggilan didukung; panggilan keluar dan negosiasi media WebRTC belum
diimplementasikan.

## Susunan proyek

Package mengikuti batas layer Baileys alih-alih menaruh semua modul di root package:

| Path | Tanggung jawab | Padanan Baileys |
|---|---|---|
| `defaults/` | Identitas browser dan konstanta protokol | `Defaults` |
| `socket/` | `WASocket`, `SocketConfig`, helper grup/komunitas | `Socket` |
| `types/` | Tipe payload publik, event, dan message builder | `Types` |
| `utils/` | Helper async, byte, event emitter, JSON | `Utils` |
| `media/` | Enkripsi/dekripsi media dan probe metadata | `Utils/messages-media` |
| `usync/` | Query device dan resolusi LID | `WAUSync` |
| `wabinary/` | Codec binary node dan helper JID | `WABinary` |
| `signal/` | Protokol Signal, session, dan Sender Keys | `Signal` |
| `auth/` | Backend penyimpanan kredensial dan key | Auth utilities |
| `appstate/` | Pemrosesan snapshot dan patch app-state | App-state utilities |
| `messages/` | Decode/encode WAProto dan message builder | `Utils/messages` |
| `connection/` | Transport WebSocket dan payload login | `Socket/socket` |
| `proto/` | Binding `WAProto` hasil generate | `WAProto` |
| `client.py` | Facade publik tingkat tinggi | `makeWASocket` surface |
| `store.py` | Cache lokal chat, kontak, dan pesan | Local store |

Gunakan import publik melalui `pyleys` bila memungkinkan. Layer bawah dikelompokkan
agar batas socket, tipe, utility, dan protokol tetap terlihat.

## Contoh

Instal dan inisialisasi package CLI terpisah:

```bash
python -m pip install pyleys-cli
pyleys-cli init
pyleys-cli run --mode repl
```

`init` membuat `PyLeys.toml`; edit konfigurasi auth, socket, dan callback sebelum
menjalankan. Gunakan `pyleys-cli run --mode listen` untuk menonaktifkan REPL
interaktif sambil tetap mendengarkan pesan dan menjalankan callback. Fungsi
callback menerima `(client, MessageUpsert)` dan merupakan kode Python lokal tepercaya.

Untuk contoh kode yang memakai API Python langsung, lihat
`examples/simple_cli.py`.

Helper QR saja:

```bash
python examples/login_qr.py
```

Smoke test end-to-end otomatis terhadap akun tertaut nyata:

```bash
tools/e2e_smoke.sh --jid <your-jid> --auth ./auth
```

### Mengambil riwayat chat lama dengan aman

Jangan meminta ekspor seluruh riwayat ponsel. Jalankan `appsync`, biarkan client tetap
terhubung agar pesan terbaru mengisi cache lokal, lalu gunakan
`sync_chat <jid> <count>` dari CLI. Permintaan memerlukan satu pesan yang sudah
tersimpan di chat tersebut sebagai anchor, sama seperti API riwayat Baileys.

## Pengembangan

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"

ruff check .
ruff format .
python -m mypy src/pyleys
python -m pytest -q
```

Hook pre-commit opsional:

```bash
pre-commit install
```

## Tautan proyek

- GitHub: [Elang-elang/PyLeys](https://github.com/Elang-elang/PyLeys)
- PyPI: [pyleys](https://pypi.org/project/pyleys/)

## Regenerasi file generated

Tabel token `wabinary` dibuat dari checkout Baileys:

```bash
git clone https://github.com/WhiskeySockets/Baileys.git /path/to/Baileys
python3 tools/gen_wabinary_constants.py --baileys /path/to/Baileys
```

`proto/WAProto.proto` berasal dari Baileys dan dipatch untuk `protoc`:

```bash
python3 tools/patch_waproto_for_protoc.py
protoc -Iproto --python_out=src/pyleys/proto proto/WAProto.proto
```

## Dokumentasi

- [Referensi API Bahasa Indonesia](API_REFERENCE.md)
- [English API reference](../en/API_REFERENCE.md)

## Kredit

- Terinspirasi library TypeScript Baileys (MIT): https://github.com/WhiskeySockets/Baileys
- Dikelola oleh Elang Muhammad

## Kontribusi

Lihat [`CONTRIBUTING.md`](../../CONTRIBUTING.md), [`CODE_OF_CONDUCT.md`](../../CODE_OF_CONDUCT.md),
dan [`SECURITY.md`](../../SECURITY.md).
