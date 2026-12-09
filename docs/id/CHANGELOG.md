# Changelog

<p align="center">
  <a href="../en/CHANGELOG.md">English</a> ·
  <a href="CHANGELOG.md"><b>Bahasa Indonesia</b></a>
</p>

Semua perubahan penting pada PyLeys dicatat di sini. Format mengikuti
[Keep a Changelog](https://keepachangelog.com/), dan versioning mengikuti
[Semantic Versioning](https://semver.org/).

## [0.1.5b5] - 2026-12-09

### Diubah

- Profil perangkat dan browser berhasil diuji untuk login WhatsApp. Dokumentasi kini menyarankan `Devices` untuk `SocketConfig.browser` dan tetap mencantumkan `Browsers` sebagai API tuple lama.
- Dokumentasi API publik dan contoh kini memakai `WAClient` sebagai nama client tingkat tinggi.

## [0.1.5b0] - 2026-12-06

### Ditambahkan

- Profil `Devices` untuk identitas desktop, app, dan browser pada Windows, Mac OS, Ubuntu/Linux, Chrome OS, Android, iOS, dan iPad; tuple `Browsers` lama tetap didukung.
- Distribusi mandiri `pyleys-cli` dengan command `init`/`run`, konfigurasi TOML, dan callback pesan.
- Lifecycle socket `destroy()`, error query bertipe 408/409, isolasi kegagalan handler internal, backup `.bak` serta error auth korup, enumerasi/transaksi key store, dan metadata `MessageAssociation` pada pengiriman/relay protobuf.
- Upload media raw newsletter dan payload edit/hapus post channel; `WAMessageKey.server_id` membawa ID server channel.
- `get_latest_version()` mengambil versi WhatsApp Web terbaru dari `sw.js`; `SocketConfig.version` kini menyelesaikan nilai `"latest"` pada koneksi pertama.
- `EventError` menggantikan nama publik lama `EventEmitterError`.
- Normalisasi media dan pembuatan waveform opsional berbasis FFmpeg; kegagalan tool menghasilkan `MediaConversionError`.

### Diubah

- Metadata paket kini menyatakan PyLeys berstatus Beta.
- `MessageBuilder.sticker()` kini menerima field audio stiker; builder terpisah `sticker_audio()` dihapus.
- Pemrosesan pesan masuk dibatasi dan memberi backpressure; kegagalan task background dilaporkan melalui event error bertingkat.
- Handshake gagal kini mereset socket parsial, auth persisten memakai lease eksklusif lintas proses, dan file auth ditulis melalui file sementara acak yang eksklusif.
- Path media keluar diproses, dienkripsi, dan diunggah per chunk melalui file sementara. Normalisasi FFmpeg opsional; perilaku unduhan tetap sama.

### Diperbaiki

- Windows Desktop kini mengiklankan `WIN_HYBRID`; profil browser tetap memakai `WEB_BROWSER`, payload App tidak mengirim `webInfo`, dan display pairing memakai label browser/OS.
- Pencarian sesi Signal kini mengubah JID nomor telepon yang sudah dipetakan menjadi LID untuk semua varian pesan, dan melaporkan kegagalan setup pre-key sebelum enkripsi.

## [0.1.0a3] - 2026-11-30

### Diubah

- Constructor auth kini konsisten menggunakan `config=`, dan mixin client mengimpor dependency yang diperlukan tanpa import bag bersama.
- Kegagalan listener memakai event bertingkat `error.*` dengan payload `EventError`; kegagalan internal protocol handler dilaporkan sebelum dilempar ulang.
- Antrean event publik dan handshake dibatasi, dikuras saat client ditutup, dan menyediakan ukuran antrean. `flush()` kini asynchronous untuk mempertahankan backpressure.
- Unduhan media memverifikasi MAC secara default, menolak target URL lokal/private, membatasi ukuran default 256 MiB, dan memakai timeout yang dapat dikonfigurasi.
- Frame WebSocket memiliki batas default 64 MiB yang dapat dikonfigurasi; penyimpanan auth memakai permission ketat dan pembaruan file atomik.
- Dekode app-state kini melempar typed error untuk versi dan JSON index yang invalid, bukan diam-diam mereset atau melewatinya.
- Pembacaan `SQLiteStore` tetap dari memori, sedangkan penulisan berjalan asynchronous di worker thread; factory client memuat cache awal di luar event loop.
- Request media mematok alamat DNS terverifikasi pada koneksi HTTP/TLS dan menyediakan `download_message_media_stream()` untuk output dekripsi per chunk.
- Request pairing code kini mengembalikan `None` kecuali auth state belum terdaftar dan belum memiliki identitas tertaut.
- `download_message_media(..., stream=True)` kini mengembalikan async iterator media bertipe, dengan hasil default tetap bytes.
- Exception client, Signal, dan app-state kini berada pada hierarki publik `PyLeysError`; `WAClient` diekspor sebagai nama client tingkat tinggi.
- `send_message()` memakai bentuk mapping content seperti Baileys; teks dikirim dengan `{"text": ...}`.
- Audio sticker memakai content `sticker` dengan field `audio` opsional pada tingkat yang sama.
- Client tingkat tinggi dipisah menjadi mixin domain di `pyleys.client`.

### Ditambahkan

- `relay_message()` untuk mengirim protobuf WAProto `Message` yang sudah dibentuk.
- Metadata EXIF paket sticker (`creator`, `name_pack`, `pack_id`, `emojis`) serta field protobuf untuk
  Lottie, label aksesibilitas, dan sticker buatan AI.

## [0.1.0a2] - 2026-11-29

### Fixed

- Kode dokumentasi, README.md bermasalah dalam menampilkan dokumentasi.

## [0.1.0a1] - 2026-11-29

### Ditambahkan

- Package dan API publik PyLeys
- Pairing QR dan nomor telepon dengan persistence auth multi-device
- Reconnect otomatis dengan backoff terbatas setelah transport tertutup tak terduga
- Enkripsi/dekripsi pesan Signal E2E untuk 1:1 dan grup
- API terpadu `send_message()` untuk teks, media, tombol, list, native flow,
  carousel, event, produk, poll, lokasi, kontak, reaction, edit, delete, pin,
  dan pesan protobuf mentah
- Message builder fluent di `pyleys.messages` untuk payload pengiriman umum
- Ekstraksi pesan kutipan dan dukungan pengiriman `quoted=`
- Dukungan kirim/download media untuk gambar, video, audio, voice note, stiker,
  stiker-audio, dan dokumen
- Backend auth SQLite dan cache chat/kontak/pesan lokal yang durable
- API helper grup, komunitas, newsletter, profil bisnis, katalog, profil, call-link,
  dan app-state
- Payload publik dan tipe event bertipe di `pyleys.types`
- Builder Rich HTML/Rich Response eksperimental dengan peringatan kompatibilitas
  eksplisit untuk perangkat dan versi WhatsApp yang tidak mendukung
- Dokumentasi bilingual dengan default Inggris dan terjemahan Indonesia

### Diubah

- Susunan package dikelompokkan mengikuti layer Baileys: `defaults`, `socket`,
  `types`, `utils`, `media`, `usync`, `wabinary`, `signal`, `auth`, `appstate`,
  `messages`, `connection`, dan `proto`
- Helper runtime dipindahkan dari `pyleys.util` ke `pyleys.utils`
- Konfigurasi socket dan helper komunitas dipindahkan ke `pyleys.socket`
- Helper handshake dipindahkan ke `pyleys.connection`
- Helper media dipindahkan ke `pyleys.media`
- Helper USync dipindahkan ke `pyleys.usync`

### Diperbaiki

- Dokumentasi Rich HTML sekarang memakai HTML statis dan memperingatkan bahwa
  JavaScript tidak dijamin berjalan
- Pengiriman pesan Rich memunculkan warning runtime saat bergantung pada format
  Rich Response internal WhatsApp
- Ekstraksi teks yang dapat dibaca mencakup pesan tombol, list, native-flow, dan
  rich-response

### Keamanan

- Auth state, key, kode QR, dan data akun tidak boleh di-commit atau dibagikan
- Rich HTML diperlakukan sebagai eksperimental karena memakai format internal
  WhatsApp yang tidak terdokumentasi

