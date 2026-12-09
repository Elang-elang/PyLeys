# PyLeys API Reference (Bahasa Indonesia)

<p align="center">
  <a href="API_REFERENCE.md"><b>Bahasa Indonesia</b></a> ·
  <a href="../en/API_REFERENCE.md">English</a>
</p>

Dokumentasi API publik PyLeys untuk aplikasi Python async. Contoh di halaman ini menggunakan nama API PyLeys yang Pythonic dan event-style yang terinspirasi Baileys.

> API dan perilaku protokol dapat berubah seiring perkembangan WhatsApp. Lihat [README](README.md) untuk kemampuan, batasan, dan informasi proyek.

## Isi

- [Install dan import](#install-dan-import)
- [Mulai cepat](#mulai-cepat)
- [Konfigurasi socket](#konfigurasi-socket)
- [Autentikasi dan penyimpanan sesi](#autentikasi-dan-penyimpanan-sesi)
- [Event](#event)
- [Model pesan](#model-pesan)
- [Mengirim pesan](#mengirim-pesan)
- [Mengunduh media](#mengunduh-media)
- [Grup](#grup)
- [Komunitas](#komunitas)
- [Newsletter dan Business](#newsletter-dan-business)
- [Profil, status, receipt, dan presence](#profil-status-receipt-dan-presence)
- [Riwayat dan app state](#riwayat-dan-app-state)
- [Call](#call)
- [Tipe data publik](#tipe-data-publik)
- [Error](#error)
- [API level rendah](#api-level-rendah)

## Install dan import

PyLeys membutuhkan Python 3.11 atau lebih baru. Dari checkout PyLeys:

```sh
python -m pip install -e .
```

CLI terminal mandiri dipasang terpisah dengan `python -m pip install pyleys-cli`.

Import utama berasal dari package `pyleys`:

```python
from pyleys import (
    Browsers,
    Devices,
    MessageUpsert,
    SocketConfig,
    WAClient,
    make_wa_client,
)
from pyleys.messages import extract_message_text
```

`extract_message_text()` diekspor oleh `pyleys.messages`, bukan dari root `pyleys`.

## Mulai cepat

`make_wa_client()` membuat client, memuat penyimpanan sesi, dan memasang persistence kredensial otomatis. Client belum terhubung sampai `connect()` dipanggil.

```python
import asyncio

from pyleys import ConnectionUpdate, Devices, MessageUpsert, SocketConfig, make_wa_client
from pyleys.messages import extract_message_text


async def main() -> None:
    client = await make_wa_client(
        auth_folder="./auth",
        config=SocketConfig(
            browser=Devices.mac_os.chrome(),
            country_code="ID",
        ),
    )

    async def on_connection(update: ConnectionUpdate) -> None:
        if update.qr:
            print("Scan QR:", update.qr)
        if update.connection:
            print("Connection:", update.connection)

    async def on_messages(upsert: MessageUpsert) -> None:
        for message in upsert.messages:
            text = extract_message_text(message.message)
            if text:
                print(message.key.remote_jid, text)

    client.on("connection.update", on_connection)
    client.on("messages.upsert", on_messages)
    await client.connect()

    try:
        await asyncio.Event().wait()
    finally:
        await client.disconnect()


asyncio.run(main())
```

Untuk pairing dengan nomor telepon, panggil `await client.request_pairing_code(phone_number)` setelah `connect()` berhasil membuka socket, lalu masukkan kode pada WhatsApp → Perangkat tertaut → Tautkan dengan nomor telepon. PyLeys hanya mengembalikan kode setelah WhatsApp menerima request. Penolakan melempar `PairingRequestError` dengan `code`, `text`, `backoff`, dan `category` server (`rate_limited`, `phone_pairing_unavailable`, `ambiguous_bad_request`, `client_compatibility`, `device_profile_rejected`, atau `server_rejected`). Respons 400 `bad-request` sengaja dikategorikan ambigu; itu tidak membuktikan profil perangkat ditolak. Berikan `safety=True` agar request dilewati jika auth state sudah terdaftar atau memiliki identitas tertaut (`creds.me`).

## Konfigurasi socket

`SocketConfig` mengatur koneksi dan identitas client. Nilai timeout dan interval menggunakan detik.

| Field | Default | Keterangan |
| --- | --- | --- |
| `ws_url` | URL WebSocket WhatsApp | Endpoint koneksi. |
| `version` | `"latest"` | Revision terbaru WhatsApp Web diambil dari `sw.js` pada koneksi pertama. Bisa diisi tuple versi eksplisit untuk mematok versi. |
| `browser` | `Browsers.mac_os()` | **Disarankan:** `DeviceIdentity` dari `Devices`; tuple `Browsers` tetap didukung untuk kompatibilitas. |
| `country_code` | `"US"` | Kode negara client. |
| `connect_timeout_s` | `20.0` | Batas waktu tahap koneksi/handshake. |
| `max_size` | `67108864` | Ukuran maksimum frame WebSocket dalam byte; `None` menonaktifkan batas. |
| `keep_alive_interval_s` | `30.0` | Interval keepalive protokol. |
| `auto_reconnect` | `True` | Reconnect setelah koneksi tidak terduga tertutup. |
| `reconnect_delay_s` | `1.0` | Jeda awal reconnect. |
| `reconnect_max_delay_s` | `30.0` | Batas jeda reconnect. |
| `sync_full_history` | `True` | Pengaturan sync riwayat pada handshake. |
| `verify_certificates` | `True` | Verifikasi sertifikat Noise. |
| `headers` | `{}` | Header WebSocket tambahan. |

Fetcher publik ini async dan mengembalikan tuple `(major, minor, revision)`:

```python
from pyleys import get_latest_version

version = await get_latest_version()
```

Dengan default `version="latest"`, PyLeys mengambil revision saat `connect()` pertama kali
dan memakai hasilnya kembali untuk reconnect pada socket tersebut. Pengambilan membutuhkan
akses internet ke `web.whatsapp.com/sw.js`. Untuk koneksi offline atau versi yang dipatok,
berikan tuple eksplisit, misalnya `SocketConfig(version=(2, 3000, revision))`.

### Profil perangkat: `Devices` (disarankan)

Gunakan `Devices` untuk memilih identitas companion yang PyLeys iklankan saat
penautan. Objek konfigurasi ini mengelompokkan profil berdasarkan sistem operasi,
lalu membedakan aplikasi (`app()`), desktop (`desktop()`), atau browser tertentu.
Profil yang tersedia dan telah diuji untuk login WhatsApp:

| Profil | Contoh |
| --- | --- |
| Aplikasi Android, iOS, dan iPad | `Devices.android.app()`, `Devices.ios.app()`, `Devices.ipad.app()` |
| Desktop Windows, Linux, dan macOS | `Devices.windows.desktop()`, `Devices.linux.desktop()`, `Devices.mac_os.desktop()` |
| Browser Chrome OS, Windows, Linux, dan macOS | `Devices.chrome_os.chrome()`, `Devices.windows.edge()`, `Devices.linux.firefox()`, `Devices.mac_os.safari()` |

Profil browser memakai identitas Web. Dengan sync riwayat penuh, Windows Desktop
memakai user-agent Web dengan subplatform `WIN_HYBRID`; macOS Desktop mengiklankan
`MACOS` dengan `DARWIN`. Profil App memakai user-agent sesuai platform dan tidak
mengirim `webInfo`. Display pairing code memakai label bergaya browser
(`Chrome (Android)`, misalnya), sedangkan field platform handshake menandai profil
App yang diminta. PyLeys memakai ID companion Web generik untuk pairing App; ID
Android native memerlukan attestation server-side yang belum diimplementasikan.
Display pairing code memakai label bergaya browser (`Chrome (Android)`, misalnya),
sedangkan field platform handshake menandai profil App yang diminta. PyLeys memakai
ID companion Web generik untuk pairing App; ID Android native memerlukan attestation
server-side yang belum diimplementasikan PyLeys.

```python
Devices.android.app()
Devices.ios.app()
Devices.ipad.app()
Devices.windows.desktop()
Devices.mac_os.safari()
Devices.linux.desktop()
Devices.chrome_os.chrome()
```

Profil desktop menyediakan `.browsers` serta builder `.chrome()`, `.safari()`,
`.firefox()`, `.opera()`, dan `.edge()`. Profil App hanya menyediakan `.app()`;
browser, OS, atau identitas buatan manual yang tidak didukung melempar `ValueError`
sebelum handshake dikodekan.

### Helper browser lama: `Browsers`

`Browsers` tetap tersedia untuk kode lama dan tetap mengembalikan tuple
`(sistem_operasi, nama_browser)`. Untuk kode baru, gunakan profil bertipe `Devices`.

```python
Browsers.mac_os("Chrome")
Browsers.appropriate("Chrome")
```

Kedua helper mengatur identitas handshake companion; keduanya tidak menjalankan
aplikasi WhatsApp yang terpasang.

## Autentikasi dan penyimpanan sesi

### `make_wa_client()`

```python
await make_wa_client(
    *,
    auth_folder=None,
    auth_file=None,
    auth_database=None,
    config=None,
    store_path=None,
) -> WAClient
```

Pilih paling banyak satu backend auth. Jika semuanya tidak diberikan, PyLeys memakai folder `./auth`. Fungsi ini mengembalikan `WAClient` dan memasang penyimpanan kredensial otomatis.

| Argumen | Makna |
| --- | --- |
| `auth_folder` | Auth multi-file yang kompatibel dengan pola Baileys. |
| `auth_file` | Satu file JSON untuk kredensial dan key Signal. |
| `auth_database` | Database SQLite untuk kredensial dan key Signal. |
| `config` | `SocketConfig`; default dibuat jika tidak diberikan. |
| `store_path` | Lokasi cache chat terpisah atau bersama, sesuai backend. |

Memberikan lebih dari satu backend auth menyebabkan `ValueError`.

### Constructor manual

Untuk mengelola persistence sendiri, gunakan constructor class berikut. Semuanya mengembalikan tuple `(client, auth_state)`:

```python
client, auth_state = await WAClient.from_auth_folder(
    "./auth", config=SocketConfig(), store_path="./cache.sqlite3"
)
client, auth_state = await WAClient.from_auth_file("./session.json")
client, auth_state = await WAClient.from_auth_database("./session.sqlite3")
```

Pasang listener `creds.update` dan panggil `save_creds()`:

```python
async def on_creds_update(_creds) -> None:
    await auth_state.save_creds()


client.on("creds.update", on_creds_update)
```

Signal keys ditulis melalui key store backend yang sama. Layout auth:

| Backend | Isi |
| --- | --- |
| `MultiFileAuthState` | `creds.json` dan file key terpisah di folder. |
| `SingleFileAuthState` | Kredensial dan key di satu JSON file. |
| `SQLiteAuthState` | Kredensial dan key di tabel SQLite. |

`auth_state.keys` menyediakan `get(key_type, ids)`, `list_ids(key_type)`,
`list(key_type)`, `set(mapping)`, `clear()`, dan `transact_with(records, work)`.
`list_ids()` mengembalikan ID key untuk satu kategori. `transact_with()` menahan
perubahan key untuk record `(key_type, key_id)` yang dideklarasikan lalu
melakukan commit hanya jika `work` selesai sukses; commit lintas banyak file
tidak atomik.

File dan database auth memakai permission filesystem yang ketat serta penggantian file atomik bila berlaku. Isinya tidak dienkripsi oleh PyLeys; lindungi folder dan backup. `auth_folder` menyimpan cache chat default di `pyleys.sqlite3` dalam folder auth. Untuk `auth_file`, cache default adalah `pyleys.sqlite3` di samping file auth. `auth_database` memakai database itu juga untuk cache chat, kecuali `store_path` diberikan.

`SQLiteStore` menyajikan pembacaan dari memori. Method `upsert_chat()`, `upsert_contact()`, `add_message()`, dan `close()` bersifat async serta menjalankan operasi SQLite di worker thread. Factory client juga memuat cache awal di luar event loop.

Semua layout auth berisi rahasia sesi. Lindungi dari commit, log, dan akses yang tidak perlu.

## Event

Listener dipasang dengan `client.on(event, handler)`. Callback boleh fungsi biasa atau async; pengiriman callback aplikasi dilakukan asynchronous dalam urutan FIFO.

Handler dapat didaftarkan langsung atau dengan decorator. Pemanggilan langsung tetap mengembalikan `None`; decorator mengembalikan fungsi handler yang sama.

```python
async def on_messages(upsert: MessageUpsert) -> None:
    print(len(upsert.messages))


client.on("messages.upsert", on_messages)


@client.on("messages.upsert")
async def log_messages(upsert: MessageUpsert) -> None:
    print("batch:", upsert.type)
```

### Event standar

Nama event standar tersedia sebagai `EventName` untuk autocomplete. Labelnya kompatibel dengan event Baileys; PyLeys juga memiliki event tambahan seperti `message.decrypted`, `stanza.call`, `app_state.sync`, dan `node`.

| Event | Kapan PyLeys mengirimnya |
| --- | --- |
| `connection.update`, `creds.update` | Perubahan koneksi dan kredensial. |
| `messaging-history.set`, `messaging-history.status` | Batch hasil sinkronisasi riwayat; status `complete` dikirim saat progress mencapai 100%. |
| `chats.upsert`, `chats.update`, `chats.delete`, `chats.lock` | Chat dari riwayat dan perubahan chat yang berhasil diproses dari app-state sync. |
| `contacts.upsert`, `contacts.update`, `lid-mapping.update` | Perubahan kontak atau pemetaan PN/LID dari app-state sync. |
| `presence.update` | Stanza presence yang diterima. |
| `messages.upsert`, `messages.delete`, `messages.update`, `messages.reaction` | Pesan masuk, revoke, edit, dan reaction yang dapat dikenali dari pesan terdekripsi. |
| `message-receipt.update` | Receipt delivery/read/play yang diterima. |
| `groups.upsert`, `groups.update`, `group-participants.update` | Metadata grup yang diambil dan perubahan grup/anggota melalui API PyLeys. |
| `group.join-request` | Hasil pemrosesan persetujuan/penolakan permintaan masuk grup. |
| `group.member-tag.update` | Pesan protokol label anggota grup. |
| `blocklist.set`, `blocklist.update` | Hasil fetch blocklist dan perubahan melalui API block/unblock. |
| `call` | Offer panggilan masuk; `stanza.call` tetap menyediakan node mentah. |
| `labels.edit`, `labels.association` | Mutasi label yang dikenali dari app-state sync. |
| `newsletter.reaction`, `newsletter.view`, `newsletter-participants.update`, `newsletter-settings.update` | Update saluran/newsletter yang diproses PyLeys. |
| `settings.update` | Setting akun yang dikenali dari app-state sync. |
| `message-capping.update` | Notifikasi MEX `MessageCappingInfoNotification`. |
| `messages.media-update` | Respons permintaan unggah ulang media berisi media terenkripsi atau error. |

`ConnectionUpdate.is_new_login` menandai stanza protokol `pair-success`; field ini bukan konfirmasi bahwa ponsel utama sudah selesai menampilkan perangkat tertaut. Pada pairing kode, PyLeys baru menandai kredensial `registered` setelah respons IQ `companion_finish` bertipe `result`. Tetap pastikan perangkat terlihat di layar **Perangkat tertaut** sebelum menyatakan pairing selesai.

Event `history.sync` diganti menjadi `messaging-history.set` agar sama dengan Baileys. Event PyLeys khusus tetap tersedia dan tidak masuk ke daftar standar tersebut.

```python
from pyleys import EventName


def on_presence(event) -> None:
    print(event)


client.on("presence.update", on_presence)
```

Payload beberapa event masih berupa `dict`/`list` berisi data Python hasil parsing. Payload bertipe penuh tersedia untuk `messages.upsert`, `connection.update`, `message.decrypted`, dan `stanza.call`.

`MessageUpsert.type` bernilai `"notify"` atau `"append"`. Gunakan key dan timestamp untuk deduplikasi/penentuan kebijakan replay; jangan mengasumsikan setiap pesan baru selalu datang sebagai `notify`.

### Mengelola listener

```python
client.on("messages.upsert", on_messages)
client.once("connection.update", on_first_update)
client.off("messages.upsert", on_messages)
client.remove_all_listeners("messages.upsert")
```

- `once()` menghapus listener setelah satu event cocok.
- `off()` menghapus satu listener aplikasi.
- `remove_all_listeners(event=None)` menghapus listener aplikasi untuk event tersebut, atau semua event jika `None`.
- `wait_for(event, predicate=None, timeout_s=None)` mengembalikan payload event. Timeout menyebabkan `TimeoutError`.
- `iter_messages()` membuat async iterator dari `MessageUpsert`; buat iterator sebelum `connect()` agar tidak kehilangan event awal.

```python
messages = client.iter_messages()
await client.connect()
async for batch in messages:
    for message in batch.messages:
        print(message.key.remote_jid)
```

### Buffering event

`buffer()` menahan event state yang dapat digabungkan. `await flush()` menutup satu tingkat buffer dan memasukkan batch ke dispatcher bila sudah siap. Pengiriman event publik memakai antrean FIFO terbatas (256 batch); listener lambat memberi backpressure agar penggunaan memori tidak terus bertambah. `client.event_queue_size` menampilkan jumlah antrean saat ini. `process(handler)` menerima mapping consolidated event dan mengembalikan fungsi untuk melepas processor. `create_buffered_function(work)` membungkus async function sehingga event selama operasinya dikelompokkan.

Gunakan API ini hanya jika aplikasi perlu mengelompokkan perubahan state; listener `on()` cukup untuk kebanyakan bot.

Kegagalan listener aplikasi dan processor dilaporkan sebagai `EventError` melalui `error` dan event bertingkat yang sesuai, lalu dispatch berlanjut. Kegagalan internal protocol handler dilaporkan dengan cara yang sama lalu dilempar ulang agar perilaku kegagalan pemrosesan protokol tetap terjaga. Contohnya, handler `messages.upsert` yang gagal mengirim event `error`, `error.messages`, dan `error.messages.upsert` dengan payload yang sama. Jika handler error ikut gagal, exception diteruskan ke exception handler event loop asyncio.

```python
from pyleys import EventError


@client.on("error.messages.upsert")
def on_message_handler_error(failure: EventError) -> None:
    print(failure.listener, failure.value, failure.error)
```

Event protokol tambahan seperti `node`, `node.outgoing`, `node.unhandled`, `presence`, `app_state.sync`, dan `stanza.<tag>` tersedia untuk kebutuhan observasi tingkat rendah.

## Model pesan

`MessageUpsert.messages` berisi `WAMessage`:

| Field | Tipe | Keterangan |
| --- | --- | --- |
| `key` | `WAMessageKey` | Identitas pesan dan chat. |
| `message_timestamp` | `int` | Unix timestamp. |
| `message` | WAProto `Message` | Protobuf hasil dekripsi. |
| `push_name` | `str \| None` | Nama tampilan yang disediakan WhatsApp. |
| `quoted_message` | `QuotedMessage \| None` | Pesan yang dikutip/dibalas, sudah berisi key dan teks. |

`WAMessageKey` berisi `remote_jid`, `id`, `from_me`, `participant` opsional untuk pesan grup, serta `server_id` untuk post newsletter jika tersedia.

```python
from pyleys.messages import extract_message_text


async def on_messages(batch: MessageUpsert) -> None:
    for item in batch.messages:
        print(item.key.remote_jid, item.key.from_me, item.key.id)
        print(extract_message_text(item.message))
        if item.quoted_message:
            print("quoted:", item.quoted_message.text)
```

`extract_message_text()` mengambil teks yang dikenali dan caption/placeholder yang didukung. Untuk field lain, akses protobuf `item.message` secara langsung.

`quoted_message.text` berisi teks/caption pesan yang dikutip. Untuk mengambil protobuf
mentahnya, gunakan `quoted_message.message`; `quoted_message.key` berisi
`remote_jid`, `id`, `from_me`, dan `participant` pesan yang dikutip.

## Mengirim pesan

`send_message()` adalah entry point publik tunggal untuk pengiriman pesan:

```python
message_id = await client.send_message(jid, {"text": "Hello"})
```

Argumen `content` adalah mapping yang berisi tepat satu tipe pesan. Teks dikirim sebagai `{"text": ...}`; string biasa ditolak. Media menerima bytes-like, `pathlib.Path`, string path lokal, atau URL HTTP(S).

| Isi mapping | Nilai | Opsi relevan |
| --- | --- | --- |
| `{"text": ...}` | `str` | `mentions` berisi daftar JID; `mention_all=True` menandai seluruh peserta grup. |
| `{"image": ...}` | `bytes \| Path` | `caption`, `mimetype`, `upload_timeout_s`, `mentions`, `mention_all`, `view_once`. |
| `{"audio": ...}` | `bytes \| Path` | `mimetype`, `seconds`, `ptt`, `upload_timeout_s`, `mentions`, `mention_all`, `view_once`. `ptt=True` mengirim voice note. |
| `{"voice_note": ...}` | `bytes \| Path` | `mimetype`, `seconds`, `waveform`, `upload_timeout_s`, `mentions`, `mention_all`, `view_once`. |
| `{"video": ...}` | `bytes \| Path` | `caption`, `mimetype`, `seconds`, dimensi, `gif_playback`, thumbnail, `mentions`, `mention_all`, `view_once`. |
| `{"document": ...}` | `bytes \| Path` | `caption`, `mimetype`, `filename`, `title`, `page_count`, timeout. |
| `{"sticker": ...}` | `bytes \| Path` | `mimetype`, dimensi, `is_animated`, `is_lottie`, `accessibility_label`, `creator`, `name_pack`, `ai_creator`, `emojis`, `pack_id`, `audio` opsional, `seconds`, `waveform`, thumbnail, dan timeout. |
| `{"location": {...}}` | mapping | `latitude`, `longitude`, `name`, `address`, `comment`. |
| `{"contact": {...}}` | mapping | `display_name`, `vcard`. |
| `{"contacts": [...]}` | daftar tuple | `[(display_name, vcard), ...]`, opsi `display_name`. |
| `{"poll": {...}}` | mapping | `name`, `options`, `selectable_count` opsional. Minimal dua opsi unik. |
| `{"event": {...}}` | mapping | Event grup dengan `name`, `start_time` (Unix seconds), opsional `end_time`, `description`, `location`, `join_link`, dan pengaturan tamu/reminder. |
| `{"event_invite": {...}}` | mapping | Undangan Events v2 dengan `event_id` yang sudah dibuat WhatsApp, `event_title`, dan `start_time`; dapat menyertakan caption, lokasi, tautan panggilan, thumbnail, serta status. PyLeys belum membuat Event v2 di server. |
| `{"product": {...}}` | mapping | Kartu produk katalog: snapshot produk, `business_owner_jid`, opsional metadata katalog, body/footer. Foto produk diunggah PyLeys dari bytes atau `Path`. Perlu fitur katalog WhatsApp Business yang aktif. |
| `{"buttons": {...}}` | mapping | `text`, 1–3 `buttons` dengan `text` dan `id`; opsi `header` dan `footer`. Format tombol klasik. |
| `{"list": {...}}` | mapping | `description`, `button_text`, `sections`; setiap row memiliki `title` dan `row_id`. |
| `{"native_flow": {...}}` | mapping | `text`, `buttons` dengan nama protokol dan `params`; ada helper untuk reply, URL, copy, call, dan single-select. |
| `{"template_buttons": {...}}` | mapping | `text`, maksimal 3 tombol `reply`, `url`, atau `call`; format hydrated template. |
| `{"interactive": {...}}` | mapping | Bentuk WAProto `InteractiveMessage` dalam snake_case; mendukung payload native-flow/carousel yang lebih rinci. |
| `{"carousel": {...}}` | mapping | `body`, 2–10 `cards` berbentuk `InteractiveMessage`; kartu harus berisi media header yang sudah disiapkan. |
| `{"rich_html": {...}}` | mapping | `html`, opsional `title`, `trusted_sources`, dan `force_forwarded`; HTML Rich Response eksperimental. **May not work on some devices or WhatsApp versions.** Batas HTML 256 KiB. |
| `{"rich_response": {...}}` | mapping | `sections` Rich Response mentah dan opsi `submessages`, `title`, serta `force_forwarded`. **May not work on some devices or WhatsApp versions.** |
| `{"raw_message": ...}` | WAProto `Message` | Kirim protobuf pesan yang sudah dibentuk langsung melalui jalur pesan PyLeys. Tidak tersedia untuk Status. |
| `{"reaction": {...}}` | mapping | `key: WAMessageKey`, `text`. |
| `{"edit": {...}}` | mapping | `key: WAMessageKey`, `text`. |
| `{"delete": ...}` | `WAMessageKey` | Target pesan yang akan dihapus. |
| `{"pin": ...}` | `WAMessageKey` | Sematkan pesan dengan `type=1` dan `time` 86400 (24 jam), 604800 (7 hari), atau 2592000 (30 hari); `type=2` melepas sematan. |

Untuk protobuf WAProto yang sudah dibentuk, gunakan `relay_message()`:

```python
from pyleys.proto import WAProto_pb2 as proto

message = proto.Message(conversation="Protobuf yang sudah disiapkan")
await client.relay_message(jid, message, wait_ack=True)
```

Field sticker `creator`, `name_pack`, `pack_id`, dan `emojis` ditulis ke data paket EXIF WebP. Pengeditan metadata ini memuat file sticker ke memori dan dibatasi untuk file lokal hingga 8 MiB. `is_lottie`, `accessibility_label`, dan `ai_creator` diisi pada field protobuf sticker.

Input media diproses melalui file sementara, dienkripsi, lalu diunggah per chunk dengan buffer terbatas. Jika `ffmpeg` dan `ffprobe` tersedia pada `PATH`, PyLeys menormalkan gambar ke JPEG, voice note dan audio stiker ke OGG/Opus, video ke MP4, serta stiker raster ke WebP. Stiker Lottie diteruskan tanpa konversi. Jika FFmpeg tidak tersedia, perilaku lama dipertahankan; jika toolchain tersedia tetapi konversi yang diperlukan gagal, `MediaConversionError` dilempar dan pesan tidak diunggah. Waveform voice note dan audio stiker dibuat otomatis jika memungkinkan. Audio biasa dan dokumen mengikuti format input. Unduhan media tidak memakai FFmpeg.

### Message builder

`MessageBuilder` menyediakan helper yang langsung menghasilkan payload siap
dikirim. Kelas chainable seperti `ButtonMessage`, `ListMessage`, `ImageMessage`,
dan `EventMessage` tersedia dari `pyleys.messages` untuk payload yang lebih
dinamis. Semua builder menghasilkan mapping biasa; upload media, validasi, dan
quote tetap diproses oleh `send_message()`.

```python
from pathlib import Path

from pyleys import MessageBuilder
from pyleys.messages import ButtonMessage

payload = ButtonMessage().text("Pilih jawaban").button("Ya", "yes").button("Tidak", "no").build()
await client.send_message(jid, payload)

payload = MessageBuilder.image(
    Path("photo.jpg"),
    caption="Foto",
    quoted=incoming,
)
await client.send_message(jid, payload)

payload = MessageBuilder.sticker(
    Path("sticker.webp"),
    audio=Path("sticker-audio.ogg"),
    seconds=2,
)
await client.send_message(jid, payload)
```

Helper tersedia untuk seluruh tipe yang didukung `send_message()`, termasuk
media, button/list, event, product, rich/carousel, poll, lokasi, kontak, dan
operasi reaction/edit/delete/pin. Opsi lanjutan dapat diberikan sebagai keyword
helper atau melalui `.options(...)` pada kelas chainable. Payment belum
didukung oleh `send_message()`, sehingga belum memiliki builder.

Contoh payload media:

```python
from pathlib import Path

await client.send_message(jid, {"image": Path("photo.jpg"), "caption": "Foto"})
await client.send_message(jid, {"audio": Path("song.mp3")})
await client.send_message(jid, {"audio": Path("note.ogg"), "ptt": True})
await client.send_message(
    jid,
    {
        "sticker": Path("sticker.webp"),
        "audio": Path("sticker-audio.ogg"),  # Ogg/Opus
        "seconds": 2,
        "is_animated": True,
        "creator": "PyLeys",
        "name_pack": "Demo pack",
        "ai_creator": True,
    },
)
await client.send_message(
    jid, {"text": "Halo @6281234567890"}, mentions=["6281234567890@s.whatsapp.net"]
)
await client.send_message(jid, {"image": Path("photo.jpg"), "view_once": True})
await client.send_message(jid, {"document": Path("report.pdf"), "filename": "report.pdf"})
await client.send_message(jid, {"location": {"latitude": -6.2, "longitude": 106.8}})
```

Balasan quote memakai opsi umum `quoted`. Nilainya dapat berupa `WAMessage` yang
diterima dari `messages.upsert`, `QuotedMessage`, atau `WAMessageKey`:

```python
async def reply_to_incoming(batch):
    for incoming in batch.messages:
        await client.send_message(
            incoming.key.remote_jid,
            "Balasan saya",
            quoted=incoming,
        )
```

Quote tidak diterapkan pada pesan newsletter. `quoted_message` yang diterima
bisa langsung diteruskan kembali sebagai `quoted=incoming.quoted_message`.

Event hanya dikirim ke grup. Waktu menggunakan Unix seconds:

```python
import time

start_time = int(time.time()) + 3600
await client.send_message(
    "120000000000000000@g.us",
    {
        "event": {
            "name": "Rapat komunitas",
            "description": "Pertemuan bulanan",
            "start_time": start_time,
            "end_time": start_time + 3600,
            "location": {
                "name": "Balai warga",
                "degrees_latitude": -6.2,
                "degrees_longitude": 106.8,
            },
            "extra_guests_allowed": False,
        }
    },
)
```

`event_invite` memakai protobuf Events v2 (field 122), yang berbeda dari event grup klasik di atas. `event_id` harus berasal dari event yang telah dibuat oleh WhatsApp; ID acak tidak akan membuat event valid. PyLeys saat ini hanya membentuk dan mengirim undangan tersebut.

Kartu produk membutuhkan data snapshot katalog dan foto produknya. `business_owner_jid` harus berupa JID akun bisnis pemilik katalog:

```python
await client.send_message(
    jid,
    {
        "product": {
            "business_owner_jid": "6281234567890@s.whatsapp.net",
            "product": {
                "product_id": "sku-001",
                "title": "Contoh produk",
                "description": "Deskripsi singkat",
                "currency_code": "IDR",
                "price_amount1000": 25000000,
                "product_image": Path("product.jpg"),
            },
            "catalog": {"title": "Katalog toko", "description": "Produk pilihan"},
            "body": "Produk tersedia",
        }
    },
)
```

Field produk mengikuti snapshot WAProto; PyLeys tidak membuat produk katalog atau memeriksa bahwa `product_id` terdaftar. WhatsApp dapat menolak pesan bila data tidak cocok dengan katalog akun.

Pesan interaktif dan Rich Response tetap dikirim melalui `send_message()`:

```python
await client.send_message(
    jid,
    {
        "buttons": {
            "text": "Pilih jawaban",
            "buttons": [{"text": "Ya", "id": "yes"}, {"text": "Tidak", "id": "no"}],
        }
    },
)
await client.send_message(
    jid,
    {
        "list": {
            "description": "Pilih menu",
            "button_text": "Buka daftar",
            "sections": [
                {
                    "title": "Menu",
                    "rows": [
                        {"title": "Profil", "row_id": "profile"},
                        {"title": "Bantuan", "row_id": "help", "description": "Panduan bot"},
                    ],
                }
            ],
        }
    },
)
await client.send_message(
    jid,
    {
        "native_flow": {
            "text": "Buka halaman atau pilih jawaban",
            "buttons": [
                {"name": "quick_reply", "params": {"display_text": "Lanjut", "id": "continue"}},
                {
                    "name": "cta_url",
                    "params": {"display_text": "Dokumentasi", "url": "https://example.com"},
                },
            ],
        }
    },
)
await client.send_message(
    jid,
    {
        "rich_html": {
            "title": "Kartu interaktif",
            "html": "<h2>Halo</h2><p>Ini <b>rich text</b>.</p>",
        }
    },
)
```

Rich HTML memakai format internal yang tidak terdokumentasi dan **may not work on some devices or WhatsApp versions**. JavaScript tidak dijamin dijalankan, jadi contoh di atas memakai HTML statis.

Untuk payload protokol yang belum memiliki helper khusus, `raw_message` menerima protobuf WAProto langsung:

```python
from pyleys.proto import WAProto_pb2

raw = WAProto_pb2.Message()
raw.conversation = "Pesan protobuf langsung"
await client.send_message(jid, {"raw_message": raw})
```

Payload mentah melewati validasi per jenis pesan; gunakan hanya field WAProto yang memang didukung WhatsApp.

Respons tombol, daftar, dan native-flow tetap tersedia pada protobuf `WAMessage.message` di event `messages.upsert`; `extract_message_text()` mengambil pilihan teks/ID yang umum. Native Flow dan Rich Response memakai format protokol internal yang tidak didokumentasikan resmi. Rich HTML dan Rich Response **may not work on some devices or WhatsApp versions**. `interactive` dan `carousel` adalah jalur tingkat protokol; media pada header kartu harus sudah berbentuk field protobuf WAProto.

### Pencarian cache pesan dan pesan yang dihapus

`client.search_messages(query, chat_jid=None, limit=50)` mencari teks di cache lokal, dengan hasil terbaru lebih dahulu. `client.find_message(chat_jid, message_id)` mengambil satu pesan cache berdasarkan ID. Keduanya tidak meminta riwayat baru ke server; hasil hanya mencakup pesan yang sudah masuk ke store.

Event `messages.delete` menyediakan key pesan yang ditarik. Bot dapat mencari salinan yang masih tersimpan:

```python
@client.on("messages.delete")
def on_message_deleted(update: dict[str, object]) -> None:
    for key in update.get("keys", []):
        cached = client.find_message(key.remote_jid, key.id)
        if cached:
            print("Pesan yang ditarik:", cached.text)
```

Ini hanya membantu menangani pesan yang telah tersimpan sebelum event penghapusan. Cache SQLite menyimpan ringkasan teks, bukan payload protobuf atau media; setelah proses dimulai ulang, pesan yang dihapus tidak dapat dipulihkan dari cache itu.

### WhatsApp Status/Story

Story yang diteruskan ke perangkat muncul pada `messages.upsert`; cek `message.is_status`. Ini berbeda dari `fetch_status()`, yang hanya membaca teks About profil. Untuk mengirim Story teks atau media, gunakan JID `status@broadcast` dan beri audiens secara eksplisit:

```python
await client.send_message(
    "status@broadcast",
    {"image": Path("story.jpg"), "caption": "Halo"},
    status_jid_list=["6281234567890@s.whatsapp.net"],
)
```

`status_jid_list` wajib dan menerima JID kontak. Story teks, gambar, video, audio, serta voice note didukung. Untuk membaca Story yang diterima, panggil `download_message_media(message.message)`; fungsi ini membuka wrapper pesan seperti view-once sebelum mengunduh. `read_messages([message.key])` mengirim receipt dengan JID pengirim Story.


Contoh operasi pesan:

```python
key = message.key
await client.send_message(key.remote_jid, {"reaction": {"key": key, "text": "👍"}})
await client.send_message(key.remote_jid, {"edit": {"key": key, "text": "Updated"}})
await client.send_message(key.remote_jid, {"delete": key})
await client.send_message(key.remote_jid, {"pin": key, "type": 1, "time": 86400})
```

Semua jenis menerima opsi umum berikut melalui mapping atau keyword:

| Opsi | Default | Keterangan |
| --- | --- | --- |
| `fanout` | `True` | Kirim ke target multi-device yang ditemukan. |
| `include_phash` | `False` | Sertakan participant hash bila jalur pengiriman mendukungnya. |
| `wait_ack` | `False` | Tunggu ACK server. |
| `timeout_s` | `15.0` | Timeout menunggu ACK. |
| `upload_timeout_s` | sesuai helper media | Timeout upload media. |
| `status_jid_list` | wajib untuk Story | Daftar JID audiens saat tujuan `status@broadcast`; ditolak untuk tujuan lain. |

Mengirim lebih dari satu tipe dalam satu mapping atau memberikan opsi yang tidak berlaku akan menghasilkan `ValueError` atau `TypeError`. Hasil sukses adalah ID pesan yang dibuat; `wait_ack=True` juga menunggu ACK, bukan tanda pesan dibaca.

## Mengunduh media

`download_message_media(message, validate=True, max_bytes=256 MiB, timeout_s=30, stream=False)` mengunduh dan mendekripsi `imageMessage`, `audioMessage`, `documentMessage`, `videoMessage`, dan `stickerMessage`, termasuk media di dalam wrapper view-once/ephemeral. Input dapat berupa `WAMessage.message` atau WAProto `WebMessageInfo`; hasil default-nya bytes plaintext. Atur `stream=True` untuk menerima `AsyncIterator[bytes]`.

```python
plain_bytes = await client.download_message_media(message.message)
Path("download.bin").write_bytes(plain_bytes)
```

`validate=True` memeriksa MAC media terenkripsi dan hash file plaintext bila
pesan menyediakannya. Unduhan dibatasi 256 MiB secara default; gunakan
`max_bytes=None` untuk menonaktifkan batas. Hanya URL HTTP(S) yang mengarah ke
alamat publik yang diterima, termasuk redirect. Setiap IP hasil resolusi dipatok
untuk koneksinya, dan setiap redirect divalidasi kembali. `timeout_s` mengatur
timeout request. Media location dan contact tidak mempunyai payload file untuk
diunduh.

Atur `stream=True` untuk mengonsumsi media per chunk. Respons terenkripsi
di-stream ke temporary file, MAC diperiksa sebelum chunk hasil dekripsi
diberikan, lalu plaintext didekripsi secara bertahap. Hash file diperiksa saat
iterator habis dikonsumsi.

```python
with open("media.bin", "wb") as output:
    stream = await client.download_message_media(message.message, stream=True)
    async for chunk in stream:
        output.write(chunk)
```

`download_message_media_stream()` tetap tersedia sebagai method streaming eksplisit.

Jika URL media sudah kedaluwarsa, `update_media_message(message, timeout_s=60.0)` meminta perangkat utama mengunggah ulang media. Method ini menunggu `messages.media-update`, mendekripsi respons retry, memperbarui URL pada `WAMessage`, lalu mengirim `messages.update`. `messages.media-update` tetap bisa didengar langsung untuk menangani ciphertext dan error retry sendiri.

```python
from pyleys import MediaRetryError

try:
    await client.update_media_message(message)
    media_bytes = await client.download_message_media(message.message)
except MediaRetryError as error:
    print(error.status_code, error)
```

## Grup

Group JID biasanya berakhiran `@g.us`. API grup tersedia pada `WAClient`:

| Method | Hasil / fungsi |
| --- | --- |
| `resolve_group_name(jid)` | Fetch metadata dan cache subject lokal. |
| `create_group(subject, participants)` | Membuat grup; mengembalikan response `BinaryNode`. |
| `leave_group(jid)` | Keluar dari grup. |
| `update_group_subject(jid, subject)` | Mengubah subject. |
| `update_group_participants(jid, participants, action)` | `action`: `add`, `remove`, `promote`, `demote`; mengembalikan response node. |
| `group_invite_code(jid)` | Membaca invite code atau `None`. |
| `revoke_group_invite(jid)` | Mengganti invite code. |
| `accept_group_invite(code)` | Bergabung melalui invite code. |
| `update_group_description(jid, description)` | Mengubah deskripsi; `None` menghapusnya. |
| `update_group_member_add_mode(jid, mode)` | `admin_add` atau `all_member_add`. |
| `update_group_join_approval_mode(jid, enabled)` | Menyalakan/mematikan persetujuan admin. |
| `update_group_setting(jid, setting)` | `announcement`/`not_announcement` mengatur siapa yang boleh mengirim; `locked`/`unlocked` mengatur siapa yang boleh mengubah info grup. |
| `fetch_all_groups()` | Mengambil metadata semua grup yang diikuti, keyed by JID. |
| `group_join_requests(jid)` | Mengambil permintaan bergabung yang menunggu persetujuan admin. |
| `update_group_join_requests(jid, participants, action)` | Menyetujui atau menolak permintaan bergabung. |

Perubahan anggota, pengelolaan invite, dan aksi admin tetap dibatasi oleh role dan aturan server WhatsApp.

## Komunitas

Community adalah fitur WhatsApp yang terdiri dari community dan grup tertaut. `CommunityMetadata`, `CommunityGroups`, `CommunityGroup`, dan `CommunityParticipant` merupakan tipe hasil parse PyLeys.

| Method | Kegunaan |
| --- | --- |
| `community_metadata(jid)` | Membaca metadata community/subgroup. |
| `create_community(subject, description="")` | Membuat community dan general chat. |
| `create_community_group(subject, participants, community_jid)` | Membuat subgroup tertaut. |
| `leave_community(jid)` | Keluar dari community. |
| `update_community_subject(jid, subject)` | Mengubah subject. |
| `update_community_description(jid, description)` | Mengubah deskripsi; `None` menghapusnya. |
| `link_community_group(group_jid, community_jid)` | Menautkan subgroup. |
| `unlink_community_group(group_jid, community_jid)` | Melepas subgroup. |
| `fetch_community_groups(jid)` | Membaca daftar grup tertaut. |
| `fetch_all_communities()` | Mengambil metadata semua komunitas yang diikuti. |
| `update_community_participants(jid, participants, action)` | Menambah, menghapus, promote, atau demote; mengembalikan status per peserta. |
| `community_invite_code(jid)` | Membaca invite code. |
| `revoke_community_invite(jid)` | Mengganti invite code. |
| `accept_community_invite(code)` | Bergabung melalui kode. |
| `community_invite_info(code)` | Membaca metadata dari invite code. |

Permission admin/owner diverifikasi server. Hasil API komunitas bersifat best-effort untuk berbagai variasi protokol WhatsApp.

## Newsletter dan Business

Newsletter/saluran memakai endpoint `w:mex` WhatsApp untuk metadata dan langganan, sedangkan post dikirim sebagai protobuf plaintext ke JID `@newsletter`. Metadata dibuat sebagai `NewsletterMetadata`; `newsletter_fetch_messages()` tetap mengembalikan `BinaryNode` agar field protokol yang belum dimodelkan tetap tersedia.

| Method | Kegunaan |
| --- | --- |
| `newsletter_create(name, description=None)` | Membuat newsletter. |
| `newsletter_metadata(key, lookup_type="jid")` | Mengambil metadata dari JID atau kode undangan. |
| `newsletter_follow(jid)` / `newsletter_unfollow(jid)` | Mengikuti atau berhenti mengikuti. |
| `newsletter_mute(jid)` / `newsletter_unmute(jid)` | Mengatur mute newsletter. |
| `newsletter_update(jid, name=..., description=..., picture=...)` | Memperbarui nama, deskripsi, atau foto base64. |
| `newsletter_update_picture(jid, image)` / `newsletter_remove_picture(jid)` | Memasang/menghapus foto saluran. Berikan bytes atau `Path` berisi gambar yang sudah disiapkan; PyLeys tidak melakukan resize. |
| `newsletter_subscribers(jid)` / `newsletter_admin_count(jid)` | Mengambil jumlah subscriber/admin. |
| `newsletter_fetch_messages(jid, count=20, since=None, after=None)` | Mengambil update post sebagai node protokol. |
| `subscribe_newsletter_updates(jid)` | Mengaktifkan update live dan mengembalikan durasi server. |
| `newsletter_react_message(jid, server_id, reaction=None)` | Memberi atau menghapus reaction pada post. |
| `newsletter_change_owner(jid, new_owner_jid)`, `newsletter_demote(jid, user_jid)`, `newsletter_delete(jid)` | Mengelola owner/admin atau menghapus newsletter; role akun tetap ditentukan server. |
| `get_business_profile(jid)` / `update_business_profile(...)` | Membaca atau mengubah field dasar profil Business. |
| `get_catalog(jid=None, limit=10, cursor=None)`, `get_collections(jid=None, limit=51)` | Mengambil katalog/koleksi sebagai `BinaryNode`. |
| `get_order_details(order_id, token_base64)` | Mengambil detail pesanan sebagai `BinaryNode`. |
| `delete_products(product_ids)` | Menghapus produk dan mengembalikan jumlah yang dihapus server. |

Post teks atau media dikirim lewat API tunggal `send_message()` dengan JID saluran, misalnya `await client.send_message("123456789@newsletter", {"text": "Pengumuman"})`. Newsletter mengirim envelope `plaintext`; pesan tidak memakai enkripsi Signal per-penerima seperti chat biasa.

```python
await client.send_message("123456789@newsletter", {"text": "Pengumuman baru"})
await client.send_message(
    "123456789@newsletter", {"image": Path("poster.jpg"), "caption": "Info lengkap"}
)
```

Post gambar, audio, voice note, video, dokumen, dan stiker memakai upload media
raw khusus newsletter. View-once dan product tidak didukung. Untuk post milik
sendiri, `wait_ack=True` dapat memicu `messages.update` dengan
`WAMessageKey.server_id`; edit dan hapus menggunakan key tersebut:

```python
key = WAMessageKey(
    remote_jid="123456789@newsletter", id=message_id, from_me=True, server_id=server_id
)
await client.send_message(
    key.remote_jid, {"edit": {"key": key, "text": "Pengumuman yang diperbaiki"}}
)
await client.send_message(key.remote_jid, {"delete": key})
```

Penghapusan post membutuhkan server ID. Edit dan hapus hanya berlaku untuk
post sendiri; cache lokal tidak diubah oleh mutasi channel ini.

Listener saluran memakai `client.on()` seperti event lain: `newsletter.reaction`, `newsletter.view`, `newsletter-participants.update`, `newsletter-settings.update`, dan `messages.upsert` untuk post baru.

App-state chat operations mirror Baileys for common actions: `archive_chat(jid, archived=True, messages=None)`, `mute_chat(jid, mute_until_ms=0)`, `pin_chat(jid, pinned=True)`, `star_message(jid, message_id, from_me=..., starred=True)`, `mark_chat_read(jid, messages, read=True)`, `clear_chat(jid, messages)`, `delete_chat(jid, messages)`, `delete_message_for_me(message)`, `update_disable_link_previews_privacy(disabled)`, quick reply operations, and label operations. Pass message ranges in newest-to-oldest order, matching Baileys. These operations require a valid app-state sync key from a paired account.

Query `w:mex` memakai ID operasi yang dipakai Baileys saat ini. WhatsApp dapat mengganti ID atau bentuk response, sehingga dukungan newsletter perlu diverifikasi ulang ketika protokol berubah. Pembuatan dan pengeditan produk serta upload foto sampul/katalog Business tidak tersedia.

## Profil, status, receipt, dan presence

| Method | Keterangan |
| --- | --- |
| `get_contact(jid)` | Membaca contact cache lokal atau `None`. |
| `get_display_name(jid)` | Nama terbaik dari cache history/push name; group menggunakan subject cache. |
| `profile_picture_url(jid, picture_type="preview")` | Mengambil URL foto profil atau `None`; `picture_type` dapat `preview` atau `image`. |
| `fetch_status(*jids)` | Mapping JID ke about/status; `None` unavailable, `""` hidden/blocked, string non-empty adalah nilai status. |
| `set_status(status)` | Mengubah teks About akun sendiri. |
| `send_receipt(jid, message_id, receipt_type="read")` | Mengirim receipt `read`, `read-self`, atau `played`; participant grup opsional. |
| `read_messages(messages)` | Menandai daftar `WAMessageKey` telah dibaca. |
| `set_presence(available=True)` | Mengatur presence available/unavailable. |
| `send_chatstate(jid, state)` | Mengirim `composing`, `paused`, atau `recording`. |
| `set_typing(jid, typing=True)` | Helper untuk typing; `False` mengirim paused. |
| `set_recording(jid, recording=True)` | Helper untuk recording; `False` mengirim paused. |
| `fetch_privacy_settings()` | Mengambil pengaturan privasi keyed by kategori WhatsApp. |
| `update_privacy_setting(name, value)` | Mengubah kategori `messages`, `calladd`, `last`, `online`, `profile`, `status`, `readreceipts`, atau `groupadd`. |
| `update_messages_privacy(value)` | Mengubah kategori privasi `messages`. |
| `update_call_privacy(value)` | Mengubah kategori privasi `calladd`. |
| `update_last_seen_privacy(value)` | Mengubah kategori privasi `last`. |
| `update_online_privacy(value)` | Mengubah kategori privasi `online`. |
| `update_profile_picture_privacy(value)` | Mengubah kategori privasi `profile`. |
| `update_status_privacy(value)` | Mengubah kategori privasi `status`. |
| `update_read_receipts_privacy(value)` | Mengubah kategori privasi `readreceipts`. |
| `update_groups_add_privacy(value)` | Mengubah kategori privasi `groupadd`. |
| `fetch_blocklist()` / `update_block_status(jid, action)` | Membaca daftar blokir, atau memblokir/membuka blokir kontak yang pemetaan PN/LID-nya sudah dikenal. |
| `update_default_disappearing_mode(duration_s)` | Mengatur durasi default pesan menghilang; `0` menonaktifkannya. |

Metadata kontak dan status sebagian bergantung pada informasi yang tersedia dari server dan sync lokal.

## Riwayat dan app state

- `resync_app_state(collections=None, ...)` meminta sinkronisasi koleksi app state dan memperbarui model lokal secara best-effort.
- `request_chat_history(chat_jid, count=50)` meminta riwayat untuk satu chat. Dibutuhkan message anchor yang sudah tersimpan secara lokal.
- `request_full_history_sync()` sengaja dinonaktifkan dan mengangkat `RuntimeError`; gunakan sync normal atau permintaan per-chat yang memiliki anchor.

Cache default auth-folder menyimpan metadata chat/contact dan ringkasan teks pesan. Cache tidak menyimpan media yang diunduh maupun protobuf mentah.

## Call

Call API yang tersedia terbatas:

- `create_call_link(media, start_time=None, timeout_s=60.0)` membuat tautan audio/video dan mengembalikan token atau `None`.
- `reject_call(call_id_or_offer, call_from=None, call_creator=None, timeout_s=60.0)` menolak offer panggilan masuk. Argumen pertama bisa `BinaryNode` event `stanza.call`, sehingga ID dan creator asli dipakai langsung.

PyLeys mengirim ACK/offer receipt protokol untuk stanza panggilan masuk. Tidak tersedia API untuk memulai panggilan langsung atau negosiasi audio/video WebRTC.

```python
async def on_call(stanza: BinaryNode) -> None:
    await client.reject_call(stanza)


client.on("stanza.call", on_call)
```

## Tipe data publik

Tipe utama yang diekspor dari `pyleys`:

| Tipe | Keterangan |
| --- | --- |
| `WAClient` | Client tingkat tinggi untuk event, pesan, grup, profil, dan sync. |
| `SocketConfig`, `ClientConfig` | Konfigurasi socket dan client. |
| `BrowserIdentity`, `Browsers` | Tuple dan helper browser/platform lama. |
| `DeviceIdentity`, `Devices` | Profil desktop, app, dan browser bertipe. |
| `MessageContent`, `SendOptions` | TypedDict payload `send_message()` dan opsi. |
| `ButtonsSpec`, `CarouselSpec`, `ListSpec`, `NativeFlowSpec`, `TemplateButtonsSpec`, `RichHtmlSpec`, `RichResponseSpec` | Bentuk payload untuk pesan interaktif dan Rich Response. |
| `MessageUpsert`, `WAMessage`, `WAMessageKey` | Model pesan dan identitasnya. |
| `DecryptedMessage`, `EventHandler`, `EventError` | Payload event, typing handler, dan data kegagalan listener. |
| `ConnectionUpdate` | Perubahan koneksi/pairing. |
| `GroupMetadata`, `GroupParticipant` | Metadata grup. |
| `CommunityMetadata`, `CommunityGroups`, `CommunityGroup`, `CommunityParticipant` | Metadata komunitas. |
| `ChatInfo`, `ContactInfo`, `MessageInfo`, `SQLiteStore` | Cache lokal. |
| `AuthenticationState`, `AuthStatePersistence`, `MultiFileAuthState`, `SingleFileAuthState`, `SQLiteAuthState` | Auth dan persistence sesi. |
| `MediaUpload`, `MediaConnInfo`, `MediaHost` | Hasil/upload dan metadata koneksi media. |
| `BinaryNode` | Node protokol untuk event call atau akses socket tingkat rendah. |
| `PyLeysError` | Base exception library. |
| `PairingRequestError` | Penolakan IQ pairing dengan field server `code`, `text`, `backoff`, dan `category` konservatif. |

Kredensial dan helper auth tingkat lebih rendah berada di modul `pyleys.auth`; protobuf hasil codegen berada di `pyleys.proto.WAProto_pb2`.

### Field payload dan metadata

| Tipe | Field |
| --- | --- |
| `ConnectionUpdate` | `connection: "connecting" \| "open" \| "close" \| None`, `qr: str \| None`, `is_new_login: bool \| None` (stanza `pair-success`, bukan konfirmasi akhir UI), `last_disconnect: Exception \| None`. Hanya field yang berubah dapat diisi pada sebuah update. |
| `GroupParticipant` | `id`, `phone_number`, `lid`, `admin` (field selain `id` bisa `None`). |
| `GroupMetadata` | `id`, `subject`, `description`, `description_id`, `addressing_mode` (`"lid"` atau `"pn"`), `ephemeral_duration`, `member_add_mode`, `join_approval_mode`, `announce`, `restrict`, `participants`. |
| `CommunityParticipant` | `id`, `admin`. |
| `CommunityMetadata` | `id`, `subject`, `description`, `description_id`, `linked_parent`, `general_chat_jid`, `is_community`, `is_announcement`, `participants`. Nilai opsional dapat `None`; `participants` default daftar kosong. |
| `CommunityGroup` | `id`, `subject`, `creation`, `owner`, `size`; metadata selain `id` dan `subject` dapat `None`. |
| `CommunityGroups` | `community_jid`, `is_community`, `linked_groups`. |
| `ChatInfo` | `jid`, `name`, `pn_jid`, `lid_jid`. |
| `ContactInfo` | `jid`, `name`, `notify`, `display_name`, `verified_name`, `pn_jid`, `lid_jid`, `img_url`, `status`. `display_name` prefers the saved contact alias in `name`, then the push name in `notify`. |
| `NewsletterMetadata` | `id`, `name`, `description`, `invite`, `creation_time`, `subscribers`, `verification`, `mute_state`, `picture`. |
| `NewsletterPicture` | `id`, `direct_path`. |
| `MessageInfo` | `id`, `chat_jid`, `sender_jid`, `timestamp_s`, `text`, `from_me`, `raw`. `raw` dapat berisi protobuf bila tersedia. |

`MessageContent` adalah union `TypedDict`: satu key jenis pesan wajib, sedangkan field opsi berlaku hanya untuk jenis yang sesuai. `SendOptions` hanya berisi opsi opsional; editor/type checker akan memvalidasi nama dan tipe field melalui `py.typed`. Opsi `association` menerima `{"type": "MEDIA_ALBUM", "parent": message_or_key, "message_index": 0}` untuk mengisi `MessageContextInfo.messageAssociation`. Singkatan "HD" memilih enum dual-upload gambar atau video reguler/non-GIF; opsi ini sendiri tidak mengirim upload kedua.

### Ringkasan method `WAClient`

| Kelompok | Method publik |
| --- | --- |
| Koneksi | `connect()`, `request_pairing_code(phone_number, *, safety=False) -> str | None`, `disconnect()`, `destroy()` |
| Event | `on(event, listener)`, `once(event, listener)`, `off(event, listener)`, `remove_all_listeners(event=None)`, `wait_for(event, *, predicate=None, timeout_s=None)`, `iter_messages()` |
| Buffer event | `buffer()`, `await flush() -> bool`, `process(handler) -> remover`, `create_buffered_function(work) -> wrapper` |
| Kontak dan grup | `get_contact(jid)`, `get_display_name(jid)`, `resolve_group_name(jid)` |
| Operasi grup | `create_group(subject, participants)`, `fetch_all_groups()`, `group_join_requests(jid)`, `update_group_join_requests(jid, participants, action)`, `leave_group(jid)`, `update_group_subject(jid, subject)`, `update_group_participants(jid, participants, action)`, `group_invite_code(jid)`, `revoke_group_invite(jid)`, `accept_group_invite(code)` |
| Operasi komunitas | `community_metadata(jid)`, `fetch_all_communities()`, `create_community(subject, description="")`, `create_community_group(subject, participants, community_jid)`, `leave_community(jid)`, `update_community_subject(jid, subject)`, `update_community_description(jid, description)`, `link_community_group(group_jid, community_jid)`, `unlink_community_group(group_jid, community_jid)`, `fetch_community_groups(jid)`, `update_community_participants(jid, participants, action)`, `community_invite_code(jid)`, `revoke_community_invite(jid)`, `accept_community_invite(code)`, `community_invite_info(code)` |
| Newsletter dan business | `newsletter_create(name, description=None)`, `newsletter_metadata(key, lookup_type="jid")`, `newsletter_follow(jid)`, `newsletter_unfollow(jid)`, `newsletter_mute(jid)`, `newsletter_unmute(jid)`, `newsletter_update(jid, **updates)`, `newsletter_update_picture(jid, image)`, `newsletter_remove_picture(jid)`, `newsletter_fetch_messages(jid, ...)`, `subscribe_newsletter_updates(jid)`, `newsletter_react_message(jid, server_id, reaction=None)`, `get_business_profile(jid)`, `update_business_profile(...)`, `get_catalog(jid, ...)`, `get_collections(jid, ...)`, `get_order_details(order_id, token_base64)`, `delete_products(product_ids)` |
| Pesan dan media | `send_message(jid, content, **send_options) -> str`, `download_message_media(msg, *, stream=False) -> bytes | AsyncIterator[bytes]`, `download_message_media_stream(msg, ...) -> AsyncIterator[bytes]`, `update_media_message(message, *, timeout_s=60.0) -> WAMessage` |
| Profil dan receipt | `profile_picture_url(jid, *, picture_type="preview", timeout_s=20.0, update_store=True)`, `fetch_status(*jids, timeout_s=20.0, update_store=True)`, `set_status(status, *, timeout_s=20.0)`, `send_receipt(jid, message_id, *, participant=None, receipt_type="read")`, `read_messages(messages)`, `fetch_privacy_settings()`, `update_privacy_setting(name, value)`, `update_messages_privacy(value)`, `update_call_privacy(value)`, `update_last_seen_privacy(value)`, `update_online_privacy(value)`, `update_profile_picture_privacy(value)`, `update_status_privacy(value)`, `update_read_receipts_privacy(value)`, `update_groups_add_privacy(value)`, `fetch_blocklist()`, `update_block_status(jid, action)`, `update_default_disappearing_mode(duration_s)` |
| Presence | `set_presence(available=True)`, `send_chatstate(jid, state)`, `set_typing(jid, typing=True)`, `set_recording(jid, recording=True)` |
| Pengaturan chat | `archive_chat(jid, archived=True, *, messages=None)`, `mute_chat(jid, mute_until_ms=0)`, `pin_chat(jid, pinned=True)`, `star_message(jid, message_id, *, from_me, starred=True)`, `mark_chat_read(jid, messages, *, read=True)`, `clear_chat(jid, messages)`, `delete_chat(jid, messages)`, `delete_message_for_me(message, *, delete_media=False)`, `update_disable_link_previews_privacy(disabled)`, `add_or_edit_quick_reply(shortcut, message, *, timestamp=None)`, `remove_quick_reply(timestamp)`, `update_label(...)`, `set_chat_label(jid, label_id, labeled=True)`, `set_message_label(jid, message_id, label_id, labeled=True)` |
| Sinkronisasi | `request_full_history_sync()`, `request_chat_history(chat_jid, *, count=50)`, `resync_app_state(*, collections=None, validate_macs=True, fallback_on_mac_mismatch=True, timeout_s=60.0, max_attempts=6)` |
| Call | `create_call_link(media, *, start_time=None, timeout_s=60.0)`, `reject_call(call_id, call_from=None, *, call_creator=None, timeout_s=60.0)` |

Method async perlu dipanggil dengan `await`; `iter_messages()` mengembalikan async iterator. `request_full_history_sync()` tetap tercantum untuk menjelaskan keterbatasan API dan saat ini selalu menolak operasi dengan `RuntimeError`.

## Error

Exception spesifik berada di `pyleys.exceptions`:

| Exception | Makna |
| --- | --- |
| `PyLeysError` | Base error. |
| `ConnectionError` | Base error koneksi dan transport. |
| `TransportError`, `HandshakeError` | Kegagalan WebSocket transport atau handshake Noise/login. |
| `QueryTimeoutError`, `QueryConflictError` | Query timeout (status 408) atau ID query yang sedang dipakai ulang (status 409); keduanya mewarisi `QueryError`. |
| `ProtocolError`, `DecodeError`, `EncodeError` | Kegagalan protokol dan decode/encode binary node. |
| `AuthError`, `AuthFileCorruptError` | Load/save autentikasi; JSON auth rusak memiliki subtype khusus. Berkas auth lama dicadangkan sebagai `.bak` saat ditulis ulang. |
| `MessageError`, `SendRejectedError` | Kegagalan pesan; penolakan server menyediakan `code` dan `ack_attrs`. |
| `MediaError`, `MediaUploadError`, `MediaDownloadError`, `MediaRetryError`, `MediaConversionError` | Kegagalan upload, download/dekripsi, retry, atau konversi FFmpeg. |
| `SignalError`, `AppStateError` | Kegagalan pemrosesan Signal atau app-state; keduanya mewarisi `PyLeysError`. |

Validasi payload juga dapat mengangkat `TypeError` atau `ValueError` sebelum request dikirim.

## API level rendah

`client.socket` menyediakan `WASocket` untuk kebutuhan protokol tingkat rendah, termasuk `send_node()`, `query()`, `group_metadata()`, `get_usync_devices()`, `refresh_media_conn()`, dan `is_open`. API ini memakai `BinaryNode` dan lebih dekat ke wire protocol; kebanyakan aplikasi sebaiknya memakai method `WAClient`.

Dokumentasi ini menjelaskan API yang diekspor saat ini. Detail wire protocol yang belum distabilkan dapat berubah tanpa kompatibilitas lintas versi.
